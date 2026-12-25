# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors

"""Install a candidate engine beside the live one (#53, spec section 3).

The mini keeps one directory per version, `ollama-<version>`, and a symlink to the live one that
this module never touches. The install is: check free disk, download into
`ollama-staging-<version>`, verify the asset sha256, extract safely, require
`bin/ollama --version` to print the candidate version, record the signature state, then rename
the staging directory to its final name last. A half-installed directory therefore never
carries the final name.
"""

from __future__ import annotations

import contextlib
import hashlib
import http.client
import posixpath
import re
import shutil
import tarfile
import time
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import IO, Literal, Protocol, cast
from urllib.parse import urlsplit

from .release import Candidate
from .runner import Runner

MIN_FREE_BYTES = 5 * 1024**3
MAX_DOWNLOAD_BYTES = 2 * 1024**3
MAX_EXTRACTED_BYTES = 6 * 1024**3
MAX_MEMBERS = 20000
_FETCH_TIMEOUT_SECONDS = 60.0
_FETCH_DEADLINE_SECONDS = 1800.0
_CHUNK = 1024 * 1024

SignatureState = Literal["unsigned", "ad-hoc", "developer-id", "unknown"]


class InstallError(Exception):
    """Base class for a failed engine install."""


class ChecksumMismatch(InstallError):
    """The archive's sha256 differs from the release digest."""


class WrongVersion(InstallError):
    """`bin/ollama --version` did not print the candidate version."""


class LowDisk(InstallError):
    """Less than 5 GiB is free."""


class SignatureInvalid(InstallError):
    """A Developer ID signed binary failed `codesign --verify`."""


class UnsafeArchive(InstallError):
    """The archive holds a member that could write outside the staging directory."""


class Fetcher(Protocol):
    """Download one URL to a file."""

    def __call__(self, url: str, dest: Path) -> None:
        """Download.

        Arguments:
            url: The https URL to fetch.
            dest: The file to write.
        """
        ...


@dataclass(frozen=True)
class PreviousSignature:
    """The signature state recorded for the previous install.

    Arguments:
        signature_state: One of `unsigned`, `ad-hoc`, `developer-id`.
        team_id: The team identifier, or None.
    """

    signature_state: SignatureState
    team_id: str | None = None


@dataclass(frozen=True)
class InstallResult:
    """What an install left behind.

    Arguments:
        path: The final `ollama-<version>` directory.
        signature_state: The recorded signature state of `bin/ollama`.
        team_id: The team identifier, or None when there is none.
        notes: Lines for the attention issue (a changed state or team id).
    """

    path: Path
    signature_state: SignatureState
    team_id: str | None
    notes: list[str] = field(default_factory=list)


class _Response(Protocol):
    headers: object

    def read(self, n: int = -1, /) -> bytes: ...

    def geturl(self) -> str: ...

    def close(self) -> None: ...


class Opener(Protocol):
    """Opens a request (the seam tests replace)."""

    def open(self, request: urllib.request.Request, *, timeout: float) -> _Response:
        """Open a request.

        Arguments:
            request: The request to send.
            timeout: Per-socket timeout in seconds. Keyword only: `OpenerDirector.open` takes
                `data` second, so a positional float would become the request body.
        """
        ...


class _HttpsOnlyRedirect(urllib.request.HTTPRedirectHandler):
    """Follow a redirect only when it stays on https."""

    def redirect_request(
        self,
        req: urllib.request.Request,
        fp: IO[bytes],
        code: int,
        msg: str,
        headers: http.client.HTTPMessage,
        newurl: str,
    ) -> urllib.request.Request | None:
        """Allow a redirect only to https.

        Arguments:
            req: The request that was redirected.
            fp: The redirect response body.
            code: The HTTP status code.
            msg: The HTTP status message.
            headers: The response headers.
            newurl: The redirect target.

        Returns:
            The follow-up request.

        Raises:
            InstallError: When the target is not https.
        """
        if urlsplit(newurl).scheme.lower() != "https":
            raise InstallError("download redirected away from https")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def https_only_redirects() -> urllib.request.HTTPRedirectHandler:
    """Build the redirect handler that refuses any non-https target.

    Returns:
        A redirect handler for `urllib.request.build_opener`.
    """
    return _HttpsOnlyRedirect()


def _build_opener() -> Opener:
    """An opener with https only, no proxies, no auth or cookie handlers."""
    director = urllib.request.build_opener(
        urllib.request.ProxyHandler({}),
        urllib.request.HTTPSHandler(),
        https_only_redirects(),
    )
    return cast(Opener, director)


def urllib_fetcher(
    url: str,
    dest: Path,
    *,
    opener: Opener | None = None,
    max_bytes: int = MAX_DOWNLOAD_BYTES,
    deadline_seconds: float = _FETCH_DEADLINE_SECONDS,
    clock: Callable[[], float] = time.monotonic,
) -> None:
    """Download over https, bounded in size and total time, with no credentials.

    Arguments:
        url: The https URL to fetch.
        dest: The file to write.
        opener: The opener to use (tests inject one); defaults to an https-only, proxy-free one.
        max_bytes: Refuse a download larger than this (by Content-Length or streamed size).
        deadline_seconds: Total wall-clock budget for the whole download.
        clock: Monotonic clock in seconds.

    Raises:
        InstallError: When the URL or a redirect is not https, the size or time limit is hit, or
            the download fails.
    """
    if urlsplit(url).scheme.lower() != "https":
        raise InstallError("the engine archive URL must be https")
    started = clock()
    request = urllib.request.Request(url, headers={"User-Agent": "autobump"})
    try:
        response = (opener or _build_opener()).open(request, timeout=_FETCH_TIMEOUT_SECONDS)
        try:
            if urlsplit(response.geturl() or url).scheme.lower() != "https":
                raise InstallError("download ended on a non-https URL")
            declared = getattr(response.headers, "get", lambda _k: None)("Content-Length")
            if declared is not None and int(declared) > max_bytes:
                raise InstallError("download is larger than the size cap")
            total = 0
            with dest.open("wb") as out:
                while chunk := response.read(_CHUNK):
                    total += len(chunk)
                    if total > max_bytes:
                        raise InstallError("download is larger than the size cap")
                    if clock() - started > deadline_seconds:
                        raise InstallError("download exceeded its time limit")
                    out.write(chunk)
        finally:
            response.close()
    except InstallError:
        dest.unlink(missing_ok=True)
        raise
    except (OSError, http.client.HTTPException, ValueError) as exc:
        dest.unlink(missing_ok=True)
        raise InstallError(f"download failed: {type(exc).__name__}") from exc


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(_CHUNK):
            digest.update(chunk)
    return digest.hexdigest()


def _target_name(name: str) -> str:
    """Map an archive path to its place in the install: everything lives under `bin/`.

    The darwin archive is flat (the binary, `lib*.dylib`, `llama-server`, `mlx_metal_v*/`), and
    Ollama looks for its libraries beside itself in `bin/`, never at the version root. A name
    already under `bin/` is kept, so an archive laid out that way is not nested twice.
    """
    name = posixpath.normpath(name)
    if name == ".":
        return "bin"
    if name == "bin" or name.startswith("bin/"):
        return name
    return f"bin/{name}"


def _member_filter(member: tarfile.TarInfo, dest: str) -> tarfile.TarInfo | None:
    """Move the member under `bin/`, then apply the strict `data` filter.

    The `data` filter rejects names that leave the destination, links that leave it and device
    files, and clears setuid, setgid and sticky bits. Absolute names and `..` are rejected here
    first because the filter would silently strip a leading slash.

    Arguments:
        member: The archive member.
        dest: The extraction directory.

    Returns:
        The member to extract, moved under `bin/`.
    """
    name = member.name.removeprefix("./")
    if name.startswith("/") or ".." in Path(name).parts:
        raise tarfile.OutsideDestinationError(member, dest)
    linkname = member.linkname
    if member.islnk():
        # A hard link names another member from the archive root, so it follows the same mapping,
        # and the same absolute and `..` refusal, as a member name.
        target = linkname.removeprefix("./")
        if target.startswith("/") or ".." in Path(target).parts:
            raise tarfile.LinkOutsideDestinationError(member, dest)
        linkname = _target_name(target)
    if member.issym():
        # The filter sees the post-remap path, one directory deeper, so check the target against
        # the archive's own layout first: a symlink must not climb above the archive root.
        resolved = posixpath.normpath(posixpath.join(posixpath.dirname(name), member.linkname))
        if resolved.startswith("/") or resolved == ".." or resolved.startswith("../"):
            raise tarfile.LinkOutsideDestinationError(member, dest)
    renamed = member.replace(name=_target_name(name), linkname=linkname, deep=False)
    return tarfile.data_filter(renamed, dest)


def _check_limits(tf: tarfile.TarFile, max_bytes: int, max_members: int) -> None:
    """Refuse an archive that is too large, too many members, or names a file twice."""
    seen: set[str] = set()
    count = 0
    total = 0
    for member in tf:
        count += 1
        if count > max_members:
            raise UnsafeArchive("archive has too many members")
        total += max(member.size, 0)
        if total > max_bytes:
            raise UnsafeArchive("archive expands past the size cap")
        if member.isdir():
            continue
        target = _target_name(member.name)
        if target in seen:
            raise UnsafeArchive("archive names a member twice")
        seen.add(target)


def _extract(archive: Path, staging: Path, max_bytes: int, max_members: int) -> None:
    try:
        with tarfile.open(archive, mode="r:gz") as tf:
            _check_limits(tf, max_bytes, max_members)
        with tarfile.open(archive, mode="r:gz") as tf:
            tf.extractall(staging, filter=_member_filter)
    except tarfile.FilterError as exc:
        raise UnsafeArchive(f"unsafe archive member: {type(exc).__name__}") from exc
    except (tarfile.TarError, OSError, EOFError) as exc:
        raise InstallError(f"extraction failed: {type(exc).__name__}") from exc


def _prints_version(run: Runner, binary: Path, version: str) -> bool:
    if not binary.is_file() or binary.is_symlink():
        return False
    result = run([str(binary), "--version"])
    if result.returncode != 0:
        return False
    pattern = rf"(?<![0-9.]){re.escape(version)}(?![0-9A-Za-z_-]|\.[0-9A-Za-z])"
    return re.search(pattern, result.output) is not None


def _signature(run: Runner, binary: Path) -> tuple[SignatureState, str | None]:
    result = run(["codesign", "-dv", "--verbose=2", str(binary)])
    text = result.output
    if "not signed at all" in text:
        return "unsigned", None
    team = re.search(r"^TeamIdentifier=(\S.*)$", text, re.MULTILINE)
    team_id = team.group(1).strip() if team else None
    if team_id == "not set":
        team_id = None
    if "Authority=Developer ID" in text or (
        result.returncode == 0 and team_id and "Signature=adhoc" not in text
    ):
        return "developer-id", team_id
    if result.returncode != 0:
        return "unknown", None
    return "ad-hoc", None


def _notes(
    state: SignatureState, team_id: str | None, previous: PreviousSignature | None
) -> list[str]:
    notes: list[str] = []
    if state == "unknown":
        notes.append("Engine signature state is unknown: codesign -dv failed with other output.")
    if previous is None:
        return notes
    if previous.signature_state != state:
        notes.append(f"Engine signature state changed from {previous.signature_state} to {state}.")
    if previous.team_id != team_id:
        notes.append(
            f"Engine team identifier changed from {previous.team_id or 'none'} to "
            f"{team_id or 'none'}."
        )
    return notes


def _inspect(
    directory: Path,
    version: str,
    run: Runner,
    previous: PreviousSignature | None,
    final_path: Path,
) -> InstallResult:
    """Check an install directory's version and signature.

    Arguments:
        directory: The directory holding `bin/ollama` (staging or final).
        version: The version it must print.
        run: The command runner.
        previous: The previous install's signature record.
        final_path: The path to report in the result.
    """
    binary = directory / "bin" / "ollama"
    if not _prints_version(run, binary, version):
        raise WrongVersion(f"bin/ollama did not print version {version}")
    state, team_id = _signature(run, binary)
    if (
        state == "developer-id"
        and run(["codesign", "--verify", "--strict", str(binary)]).returncode
    ):
        raise SignatureInvalid("codesign --verify failed for a Developer ID binary")
    return InstallResult(final_path, state, team_id, _notes(state, team_id, previous))


def _clear(path: Path) -> None:
    """Remove a file, symlink or directory at `path` without following a symlink."""
    if path.is_symlink() or path.is_file():
        path.unlink()
    elif path.is_dir():
        shutil.rmtree(path)


def install_engine(
    cand: Candidate,
    *,
    local_dir: Path,
    fetch: Fetcher,
    run: Runner,
    free_bytes: Callable[[Path], int],
    previous: PreviousSignature | None = None,
    max_extracted_bytes: int = MAX_EXTRACTED_BYTES,
    max_members: int = MAX_MEMBERS,
) -> InstallResult:
    """Install the candidate engine into `local_dir/ollama-<version>`.

    Arguments:
        cand: The release to install.
        local_dir: The directory holding the per-version engine directories.
        fetch: Downloads the archive to a file.
        run: Runs `bin/ollama --version` and `codesign`.
        free_bytes: Reports free disk bytes for a path.
        previous: The previous install's signature record, to note a change.
        max_extracted_bytes: Refuse an archive whose members total more than this.
        max_members: Refuse an archive with more members than this.

    Returns:
        The final path, the recorded signature state and team id, and any notes.

    Raises:
        LowDisk: When less than 5 GiB is free.
        ChecksumMismatch: When the archive digest differs from the release digest.
        UnsafeArchive: When the archive could write outside the staging directory.
        WrongVersion: When `bin/ollama --version` does not print the candidate version.
        SignatureInvalid: When a Developer ID binary fails verification.
        InstallError: For any other failed download or extraction.
    """
    final = local_dir / f"ollama-{cand.version}"
    if final.is_symlink() or (final.exists() and not final.is_dir()):
        raise InstallError("the install path exists and is not a plain directory")
    if final.is_dir():
        return _inspect(final, cand.version, run, previous, final)
    if free_bytes(local_dir) < MIN_FREE_BYTES:
        raise LowDisk("less than 5 GiB of free disk")
    staging = local_dir / f"ollama-staging-{cand.version}"
    archive = staging.with_name(staging.name + ".tgz")
    _clear(staging)
    _clear(archive)
    staging.mkdir(parents=True)
    try:
        try:
            fetch(cand.asset_url, archive)
            if _sha256(archive) != cand.sha256.lower():
                raise ChecksumMismatch("archive sha256 differs from the release digest")
            _extract(archive, staging, max_extracted_bytes, max_members)
        finally:
            archive.unlink(missing_ok=True)
        result = _inspect(staging, cand.version, run, previous, final)
        staging.rename(final)
    except BaseException:
        with contextlib.suppress(OSError):
            _clear(staging)
        with contextlib.suppress(OSError):
            _clear(archive)
        raise
    return result
