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
import re
import shutil
import tarfile
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal, Protocol

from .release import Candidate
from .runner import Runner

MIN_FREE_BYTES = 5 * 1024**3
_FETCH_TIMEOUT_SECONDS = 300
_CHUNK = 1024 * 1024

SignatureState = Literal["unsigned", "ad-hoc", "developer-id"]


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


def urllib_fetcher(url: str, dest: Path) -> None:
    """Download over https with a timeout and no credentials.

    Arguments:
        url: The https URL to fetch.
        dest: The file to write.

    Raises:
        InstallError: When the URL is not https or the download fails.
    """
    if not url.startswith("https://"):
        raise InstallError("the engine archive URL must be https")
    request = urllib.request.Request(url, headers={"User-Agent": "autobump"})
    try:
        with (
            urllib.request.urlopen(request, timeout=_FETCH_TIMEOUT_SECONDS) as response,
            dest.open("wb") as out,
        ):
            shutil.copyfileobj(response, out, _CHUNK)
    except OSError as exc:
        raise InstallError(f"download failed: {type(exc).__name__}") from exc


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(_CHUNK):
            digest.update(chunk)
    return digest.hexdigest()


def _member_filter(member: tarfile.TarInfo, dest: str) -> tarfile.TarInfo | None:
    """Move a top-level `ollama` into `bin/`, then apply the strict `data` filter.

    The `data` filter rejects absolute names, `..`, links leaving the destination and device
    files, and clears setuid, setgid and sticky bits.
    """
    name = member.name.removeprefix("./")
    if name.startswith("/") or ".." in Path(name).parts:
        raise tarfile.OutsideDestinationError(member, dest)
    if name == "ollama":
        member = member.replace(name="bin/ollama", deep=False)
    return tarfile.data_filter(member, dest)


def _extract(archive: Path, staging: Path) -> None:
    try:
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
    tokens = re.split(r"[\s,;()]+", result.output)
    return any(token.removeprefix("v") == version for token in tokens)


def _signature(run: Runner, binary: Path) -> tuple[SignatureState, str | None]:
    result = run(["codesign", "-dv", "--verbose=2", str(binary)])
    text = result.output
    if result.returncode != 0 or "not signed at all" in text:
        return "unsigned", None
    team = re.search(r"^TeamIdentifier=(\S.*)$", text, re.MULTILINE)
    team_id = team.group(1).strip() if team else None
    if team_id == "not set":
        team_id = None
    if "Developer ID" in text or (team_id and "Signature=adhoc" not in text):
        return "developer-id", team_id
    return "ad-hoc", None


def _notes(
    state: SignatureState, team_id: str | None, previous: PreviousSignature | None
) -> list[str]:
    if previous is None:
        return []
    notes: list[str] = []
    if previous.signature_state != state:
        notes.append(f"Engine signature state changed from {previous.signature_state} to {state}.")
    if previous.team_id != team_id:
        notes.append(
            f"Engine team identifier changed from {previous.team_id or 'none'} to "
            f"{team_id or 'none'}."
        )
    return notes


def _inspect(
    final_or_staging: Path,
    version: str,
    run: Runner,
    previous: PreviousSignature | None,
    result_path: Path,
) -> InstallResult:
    binary = final_or_staging / "bin" / "ollama"
    if not _prints_version(run, binary, version):
        raise WrongVersion(f"bin/ollama did not print version {version}")
    state, team_id = _signature(run, binary)
    if (
        state == "developer-id"
        and run(["codesign", "--verify", "--strict", str(binary)]).returncode
    ):
        raise SignatureInvalid("codesign --verify failed for a Developer ID binary")
    return InstallResult(result_path, state, team_id, _notes(state, team_id, previous))


def install_engine(
    cand: Candidate,
    *,
    local_dir: Path,
    fetch: Fetcher,
    run: Runner,
    free_bytes: Callable[[Path], int],
    previous: PreviousSignature | None = None,
) -> InstallResult:
    """Install the candidate engine into `local_dir/ollama-<version>`.

    Arguments:
        cand: The release to install.
        local_dir: The directory holding the per-version engine directories.
        fetch: Downloads the archive to a file.
        run: Runs `bin/ollama --version` and `codesign`.
        free_bytes: Reports free disk bytes for a path.
        previous: The previous install's signature record, to note a change.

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
    if final.is_dir():
        return _inspect(final, cand.version, run, previous, final)
    if free_bytes(local_dir) < MIN_FREE_BYTES:
        raise LowDisk("less than 5 GiB of free disk")
    staging = local_dir / f"ollama-staging-{cand.version}"
    shutil.rmtree(staging, ignore_errors=True)
    staging.mkdir(parents=True)
    try:
        archive = staging.with_name(staging.name + ".tgz")
        try:
            fetch(cand.asset_url, archive)
            if _sha256(archive) != cand.sha256.lower():
                raise ChecksumMismatch("archive sha256 differs from the release digest")
            _extract(archive, staging)
        finally:
            archive.unlink(missing_ok=True)
        result = _inspect(staging, cand.version, run, previous, final)
        staging.rename(final)
    except BaseException:
        shutil.rmtree(staging, ignore_errors=True)
        with contextlib.suppress(OSError):
            staging.with_name(staging.name + ".tgz").unlink()
        raise
    return result
