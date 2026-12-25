# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors

"""Tests for the engine install (#53, spec section 3). No network, no real codesign."""

from __future__ import annotations

import hashlib
import io
import tarfile
import urllib.request
import urllib.response
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path

import pytest

from orchestrator.eval.autobump.install import (
    ChecksumMismatch,
    InstallError,
    InstallResult,
    LowDisk,
    PreviousSignature,
    SignatureInvalid,
    UnsafeArchive,
    WrongVersion,
    https_only_redirects,
    install_engine,
    urllib_fetcher,
)
from orchestrator.eval.autobump.release import Candidate
from orchestrator.eval.autobump.runner import RunResult

VERSION = "0.41.0"
GIB = 1024**3

_OK = RunResult(0, "")
UNSIGNED = RunResult(1, "code object is not signed at all")
ADHOC = RunResult(
    0, "Executable=/x/bin/ollama\nSignature=adhoc\nTeamIdentifier=not set\nflags=0x20002(adhoc)"
)
DEVID = RunResult(
    0,
    "Authority=Developer ID Application: Example Inc (ABCDE12345)\n"
    "Authority=Apple Root CA\nTeamIdentifier=ABCDE12345",
)
DEVID_OTHER = RunResult(
    0, "Authority=Developer ID Application: Other (ZZZZZ99999)\nTeamIdentifier=ZZZZZ99999"
)


def _stub(version: str) -> bytes:
    return f"#!/bin/sh\necho 'ollama version is {version}'\n".encode()


def _tgz(members: Callable[[tarfile.TarFile], None]) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        members(tf)
    return buf.getvalue()


def _add_file(tf: tarfile.TarFile, name: str, data: bytes, mode: int = 0o755) -> None:
    info = tarfile.TarInfo(name)
    info.size = len(data)
    info.mode = mode
    tf.addfile(info, io.BytesIO(data))


def _add_dir(tf: tarfile.TarFile, name: str) -> None:
    info = tarfile.TarInfo(name)
    info.type = tarfile.DIRTYPE
    info.mode = 0o755
    tf.addfile(info)


def good_archive(version: str = VERSION) -> bytes:
    def build(tf: tarfile.TarFile) -> None:
        # The real darwin archive is flat: binary, libraries and Metal directories at its root.
        _add_file(tf, "ollama", _stub(version))
        _add_file(tf, "libggml-base.dylib", b"lib", 0o644)
        _add_dir(tf, "mlx_metal_v4")
        _add_file(tf, "mlx_metal_v4/x.dylib", b"mlx", 0o644)

    return _tgz(build)


def _cand(data: bytes, version: str = VERSION, sha: str | None = None) -> Candidate:
    return Candidate(
        version=version,
        published_at=datetime(2026, 12, 1, tzinfo=UTC),
        asset_url="https://example.invalid/ollama-darwin.tgz",
        sha256=sha or hashlib.sha256(data).hexdigest(),
    )


def _fetcher(data: bytes, calls: list[str] | None = None) -> Callable[[str, Path], None]:
    def fetch(url: str, dest: Path) -> None:
        if calls is not None:
            calls.append(url)
        dest.write_bytes(data)

    return fetch


class FakeRunner:
    """Runs the stub for `--version` (really, via sh), fakes codesign."""

    def __init__(
        self,
        dv: RunResult = ADHOC,
        verify: RunResult = _OK,
        version_output: str | None = None,
    ) -> None:
        self.dv = dv
        self.verify = verify
        self.version_output = version_output
        self.calls: list[list[str]] = []

    def __call__(
        self,
        argv: Sequence[str],
        cwd: Path | None = None,
        env: Mapping[str, str] | None = None,
    ) -> RunResult:
        self.calls.append(list(argv))
        if argv[0] == "codesign":
            return self.verify if "--verify" in argv else self.dv
        if argv[-1] == "--version":
            if self.version_output is not None:
                return RunResult(0, self.version_output)
            text = Path(argv[0]).read_text()
            return RunResult(0, text.split("'")[1] + "\n")
        raise AssertionError(argv)


def _roomy(_: Path) -> int:
    return 50 * GIB


def _install(
    tmp_path: Path,
    data: bytes | None = None,
    run: FakeRunner | None = None,
    *,
    cand: Candidate | None = None,
    fetch: Callable[[str, Path], None] | None = None,
    free_bytes: Callable[[Path], int] = _roomy,
    previous: PreviousSignature | None = None,
    max_extracted_bytes: int = 6 * GIB,
    max_members: int = 20000,
) -> InstallResult:
    data = good_archive() if data is None else data
    return install_engine(
        cand or _cand(data),
        local_dir=tmp_path,
        fetch=fetch or _fetcher(data),
        run=run or FakeRunner(),
        free_bytes=free_bytes,
        previous=previous,
        max_extracted_bytes=max_extracted_bytes,
        max_members=max_members,
    )


def test_happy_path_installs_final_dir(tmp_path: Path) -> None:
    result = _install(tmp_path)
    final = tmp_path / f"ollama-{VERSION}"
    assert result.path == final
    assert (final / "bin" / "ollama").is_file()
    assert not (tmp_path / f"ollama-staging-{VERSION}").exists()
    assert result.signature_state == "ad-hoc"


def test_every_member_lands_under_bin_beside_the_binary(tmp_path: Path) -> None:
    """Ollama searches `bin/`, never the version root, for its libraries (#128)."""
    final = _install(tmp_path).path
    assert (final / "bin" / "libggml-base.dylib").read_bytes() == b"lib"
    assert (final / "bin" / "mlx_metal_v4").is_dir()
    assert (final / "bin" / "mlx_metal_v4" / "x.dylib").read_bytes() == b"mlx"
    assert sorted(p.name for p in final.iterdir()) == ["bin"]


def test_dot_root_member_and_dot_prefixed_names_land_under_bin(tmp_path: Path) -> None:
    def build(tf: tarfile.TarFile) -> None:
        _add_dir(tf, ".")
        _add_file(tf, "./ollama", _stub(VERSION))
        _add_file(tf, "./libllama.dylib", b"lib", 0o644)

    final = _install(tmp_path, _tgz(build)).path
    assert (final / "bin" / "libllama.dylib").is_file()
    assert sorted(p.name for p in final.iterdir()) == ["bin"]


def test_archive_already_laid_out_under_bin_is_not_nested(tmp_path: Path) -> None:
    def build(tf: tarfile.TarFile) -> None:
        _add_file(tf, "bin/ollama", _stub(VERSION))
        _add_file(tf, "bin/libllama.dylib", b"lib", 0o644)

    final = _install(tmp_path, _tgz(build)).path
    assert (final / "bin" / "libllama.dylib").is_file()
    assert not (final / "bin" / "bin").exists()


def test_checksum_mismatch_aborts(tmp_path: Path) -> None:
    data = good_archive()
    with pytest.raises(ChecksumMismatch):
        _install(tmp_path, data, cand=_cand(data, sha="0" * 64))
    assert not (tmp_path / f"ollama-{VERSION}").exists()
    assert not (tmp_path / f"ollama-staging-{VERSION}").exists()


def test_wrong_version_printed_aborts(tmp_path: Path) -> None:
    with pytest.raises(WrongVersion):
        _install(tmp_path, good_archive("0.40.9"), cand=_cand(good_archive("0.40.9"), VERSION))
    assert not (tmp_path / f"ollama-{VERSION}").exists()
    assert not (tmp_path / f"ollama-staging-{VERSION}").exists()


@pytest.mark.parametrize(
    "output",
    [
        "ollama version is 0.41.01",
        "ollama version is 0.41",
        "version 10.41.0",
        "0.41.0.1",
        "0.41.0-rc1",
    ],
)
def test_version_must_be_whole_token(tmp_path: Path, output: str) -> None:
    with pytest.raises(WrongVersion):
        _install(tmp_path, run=FakeRunner(version_output=output + "\n"))


def test_shorter_installed_version_does_not_satisfy_longer_candidate(tmp_path: Path) -> None:
    data = good_archive("0.41.2")
    with pytest.raises(WrongVersion):
        _install(tmp_path, data, cand=_cand(data, "0.41.21"))


@pytest.mark.parametrize(
    "output", ["ollama version is v0.41.0", "ollama version is 0.41.0.", "version: 0.41.0,"]
)
def test_version_tolerates_prefix_and_trailing_punctuation(tmp_path: Path, output: str) -> None:
    result = _install(tmp_path, run=FakeRunner(version_output=output + "\n"))
    assert result.path.name == f"ollama-{VERSION}"


def test_interrupted_extraction_leaves_no_final_dir(tmp_path: Path) -> None:
    data = good_archive()
    truncated = data[: len(data) // 2]
    cand = _cand(truncated)
    with pytest.raises(InstallError):
        _install(tmp_path, truncated, cand=cand)
    assert not (tmp_path / f"ollama-{VERSION}").exists()
    assert not (tmp_path / f"ollama-staging-{VERSION}").exists()


def test_existing_directory_reused_after_version_check(tmp_path: Path) -> None:
    _install(tmp_path)
    calls: list[str] = []
    run = FakeRunner()
    result = _install(tmp_path, run=run, fetch=_fetcher(b"", calls))
    assert calls == []
    assert result.path == tmp_path / f"ollama-{VERSION}"
    binary = str(result.path / "bin" / "ollama")
    assert run.calls.count([binary, "--version"]) == 1


def test_existing_directory_with_wrong_version_aborts(tmp_path: Path) -> None:
    _install(tmp_path)
    with pytest.raises(WrongVersion):
        _install(tmp_path, run=FakeRunner(version_output="ollama version is 0.1.0"))


def test_low_disk_aborts_before_download(tmp_path: Path) -> None:
    calls: list[str] = []
    with pytest.raises(LowDisk):
        _install(tmp_path, fetch=_fetcher(b"", calls), free_bytes=lambda _: 4 * GIB)
    assert calls == []
    assert list(tmp_path.iterdir()) == []


def test_developer_id_verify_failure_aborts(tmp_path: Path) -> None:
    run = FakeRunner(dv=DEVID, verify=RunResult(1, "invalid signature"))
    with pytest.raises(SignatureInvalid):
        _install(tmp_path, run=run)
    assert not (tmp_path / f"ollama-{VERSION}").exists()
    assert not (tmp_path / f"ollama-staging-{VERSION}").exists()


def test_developer_id_verified_records_team(tmp_path: Path) -> None:
    result = _install(tmp_path, run=FakeRunner(dv=DEVID))
    assert result.signature_state == "developer-id"
    assert result.team_id == "ABCDE12345"


def test_adhoc_recorded_not_aborted(tmp_path: Path) -> None:
    run = FakeRunner(dv=ADHOC, verify=RunResult(1, "would fail"))
    result = _install(tmp_path, run=run)
    assert result.signature_state == "ad-hoc"
    assert result.team_id is None
    assert not any("--verify" in c for c in run.calls)


def test_unsigned_recorded_not_aborted(tmp_path: Path) -> None:
    result = _install(tmp_path, run=FakeRunner(dv=UNSIGNED))
    assert result.signature_state == "unsigned"
    assert result.notes == []


def test_codesign_failure_is_unknown_not_unsigned(tmp_path: Path) -> None:
    result = _install(tmp_path, run=FakeRunner(dv=RunResult(127, "codesign: command not found")))
    assert result.signature_state == "unknown"
    assert any("unknown" in n for n in result.notes)


def test_failed_dv_with_developer_id_line_still_verifies(tmp_path: Path) -> None:
    bad = RunResult(
        1, "Authority=Developer ID Application: X (ABCDE12345)\nTeamIdentifier=ABCDE12345"
    )
    run = FakeRunner(dv=bad, verify=RunResult(1, "bad"))
    with pytest.raises(SignatureInvalid):
        _install(tmp_path, run=run)


def test_signature_change_adds_note(tmp_path: Path) -> None:
    prev = PreviousSignature("developer-id", "ABCDE12345")
    result = _install(tmp_path, run=FakeRunner(dv=ADHOC), previous=prev)
    assert "developer-id" in result.notes[0] and "ad-hoc" in result.notes[0]


def test_team_change_adds_note(tmp_path: Path) -> None:
    prev = PreviousSignature("developer-id", "ABCDE12345")
    result = _install(tmp_path, run=FakeRunner(dv=DEVID_OTHER), previous=prev)
    assert len(result.notes) == 1
    assert "ZZZZZ99999" in result.notes[0]


def test_unchanged_signature_has_no_note(tmp_path: Path) -> None:
    prev = PreviousSignature("developer-id", "ABCDE12345")
    result = _install(tmp_path, run=FakeRunner(dv=DEVID), previous=prev)
    assert result.notes == []


def _hostile(add: Callable[[tarfile.TarFile], None]) -> bytes:
    def build(tf: tarfile.TarFile) -> None:
        _add_file(tf, "ollama", _stub(VERSION))
        add(tf)

    return _tgz(build)


def _link(tf: tarfile.TarFile, name: str, target: str, kind: bytes) -> None:
    info = tarfile.TarInfo(name)
    info.type = kind
    info.linkname = target
    tf.addfile(info)


def _device(tf: tarfile.TarFile) -> None:
    info = tarfile.TarInfo("dev0")
    info.type = tarfile.CHRTYPE
    tf.addfile(info)


@pytest.mark.parametrize(
    "add",
    [
        lambda tf: _add_file(tf, "../escape", b"x"),
        lambda tf: _add_file(tf, "/abs/escape", b"x"),
        lambda tf: _add_file(tf, "lib/../../escape", b"x"),
        lambda tf: _link(tf, "lnk", "/etc/passwd", tarfile.SYMTYPE),
        lambda tf: _link(tf, "lnk", "../../outside", tarfile.SYMTYPE),
        lambda tf: _link(tf, "lnk", "../outside", tarfile.SYMTYPE),
        lambda tf: _link(tf, "lnk", "..", tarfile.SYMTYPE),
        lambda tf: _link(tf, "mlx/lnk", "../../outside", tarfile.SYMTYPE),
        lambda tf: _link(tf, "hard", "/etc/passwd", tarfile.LNKTYPE),
        lambda tf: _link(tf, "hard", "../outside", tarfile.LNKTYPE),
        _device,
    ],
    ids=[
        "dotdot",
        "absolute",
        "nested-dotdot",
        "sym-abs",
        "sym-up",
        "sym-up-one",
        "sym-parent",
        "sym-nested-up",
        "hard-abs",
        "hard-up",
        "dev",
    ],
)
def test_hostile_archive_rejected(tmp_path: Path, add: Callable[[tarfile.TarFile], None]) -> None:
    data = _hostile(add)
    local = tmp_path / "local"
    local.mkdir()
    with pytest.raises(UnsafeArchive):
        install_engine(
            _cand(data),
            local_dir=local,
            fetch=_fetcher(data),
            run=FakeRunner(),
            free_bytes=_roomy,
        )
    assert not (tmp_path / "escape").exists()
    assert list(local.iterdir()) == []


def test_suid_bits_are_cleared(tmp_path: Path) -> None:
    def build(tf: tarfile.TarFile) -> None:
        _add_file(tf, "ollama", _stub(VERSION), 0o4755)

    data = _tgz(build)
    result = _install(tmp_path, data)
    mode = (result.path / "bin" / "ollama").stat().st_mode
    assert mode & 0o6000 == 0
    assert mode & 0o100


def test_stale_staging_is_replaced(tmp_path: Path) -> None:
    stale = tmp_path / f"ollama-staging-{VERSION}"
    stale.mkdir()
    (stale / "junk").write_text("x")
    result = _install(tmp_path)
    assert not (result.path / "junk").exists()


def test_symlinked_final_directory_refused(tmp_path: Path) -> None:
    real = tmp_path / "elsewhere"
    real.mkdir()
    (tmp_path / "local").mkdir()
    (tmp_path / "local" / f"ollama-{VERSION}").symlink_to(real)
    with pytest.raises(InstallError):
        _install(tmp_path / "local")


def test_final_path_that_is_a_file_refused(tmp_path: Path) -> None:
    (tmp_path / f"ollama-{VERSION}").write_text("x")
    with pytest.raises(InstallError):
        _install(tmp_path)


def test_symlinked_staging_path_is_replaced(tmp_path: Path) -> None:
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    local = tmp_path / "local"
    local.mkdir()
    (local / f"ollama-staging-{VERSION}").symlink_to(elsewhere)
    result = _install(local)
    assert result.path.is_dir() and not result.path.is_symlink()
    assert list(elsewhere.iterdir()) == []


def test_hardlink_to_toplevel_ollama_is_remapped(tmp_path: Path) -> None:
    def build(tf: tarfile.TarFile) -> None:
        _add_file(tf, "ollama", _stub(VERSION))
        _link(tf, "ollama-copy", "ollama", tarfile.LNKTYPE)

    result = _install(tmp_path, _tgz(build))
    assert (result.path / "bin" / "ollama-copy").read_bytes() == _stub(VERSION)


def test_duplicate_member_names_rejected(tmp_path: Path) -> None:
    def build(tf: tarfile.TarFile) -> None:
        _add_file(tf, "ollama", _stub(VERSION))
        _add_file(tf, "bin/ollama", _stub("9.9.9"))

    with pytest.raises(UnsafeArchive):
        _install(tmp_path, _tgz(build))
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("alias", ["bin/./ollama", "bin//ollama", "./bin/ollama", "./ollama"])
def test_duplicate_names_are_compared_after_normalising(tmp_path: Path, alias: str) -> None:
    def build(tf: tarfile.TarFile) -> None:
        _add_file(tf, "ollama" if "bin" in alias else "bin/ollama", _stub(VERSION))
        _add_file(tf, alias, _stub("9.9.9"))

    with pytest.raises(UnsafeArchive):
        _install(tmp_path, _tgz(build))
    assert list(tmp_path.iterdir()) == []


def test_extracted_size_cap(tmp_path: Path) -> None:
    with pytest.raises(UnsafeArchive):
        _install(tmp_path, max_extracted_bytes=10)
    assert list(tmp_path.iterdir()) == []


def test_member_count_cap(tmp_path: Path) -> None:
    with pytest.raises(UnsafeArchive):
        _install(tmp_path, max_members=1)
    assert list(tmp_path.iterdir()) == []


class FakeResponse:
    def __init__(self, body: bytes, headers: dict[str, str] | None = None, url: str = "") -> None:
        self._body = io.BytesIO(body)
        self.headers = headers or {}
        self._url = url

    def read(self, n: int = -1) -> bytes:
        return self._body.read(n)

    def geturl(self) -> str:
        return self._url

    def close(self) -> None:
        pass


class FakeOpener:
    def __init__(self, response: FakeResponse) -> None:
        self.response = response
        self.requests: list[urllib.request.Request] = []

    def open(self, request: urllib.request.Request, *, timeout: float) -> FakeResponse:
        self.requests.append(request)
        return self.response


URL = "https://example.invalid/a.tgz"


def test_fetcher_downloads_over_https(tmp_path: Path) -> None:
    opener = FakeOpener(FakeResponse(b"abc", url=URL))
    urllib_fetcher(URL, tmp_path / "a", opener=opener)
    assert (tmp_path / "a").read_bytes() == b"abc"
    sent = {k.lower() for k in opener.requests[0].headers}
    assert "authorization" not in sent and "cookie" not in sent


def test_fetcher_with_the_real_opener_sends_timeout_as_timeout_not_body(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`OpenerDirector.open(url, data, timeout)`: a positional float becomes the body (#128)."""
    seen: list[urllib.request.Request] = []

    def https_open(_self: object, req: urllib.request.Request) -> urllib.response.addinfourl:
        seen.append(req)
        response = urllib.response.addinfourl(io.BytesIO(b"payload"), {}, req.full_url, 200)
        response.msg = "OK"  # type: ignore[attr-defined]
        return response

    monkeypatch.setattr(urllib.request.HTTPSHandler, "https_open", https_open)
    dest = tmp_path / "a"
    urllib_fetcher(URL, dest)
    assert dest.read_bytes() == b"payload"
    assert len(seen) == 1
    assert seen[0].data is None
    assert seen[0].timeout == 60.0


@pytest.mark.parametrize(
    "url", ["http://example.invalid/a", "HTTP://example.invalid/a", "file:///etc/passwd"]
)
def test_fetcher_refuses_non_https(tmp_path: Path, url: str) -> None:
    opener = FakeOpener(FakeResponse(b"abc"))
    with pytest.raises(InstallError):
        urllib_fetcher(url, tmp_path / "a", opener=opener)
    assert opener.requests == []


def test_fetcher_refuses_final_url_that_left_https(tmp_path: Path) -> None:
    opener = FakeOpener(FakeResponse(b"abc", url="http://example.invalid/a"))
    with pytest.raises(InstallError):
        urllib_fetcher(URL, tmp_path / "a", opener=opener)


def test_redirect_handler_refuses_http_target() -> None:
    handler = https_only_redirects()
    request = urllib.request.Request(URL)
    with pytest.raises(InstallError):
        handler.redirect_request(request, None, 302, "Found", {}, "http://example.invalid/b")
    followed = handler.redirect_request(
        request, None, 302, "Found", {}, "https://example.invalid/b"
    )
    assert followed is not None and followed.full_url == "https://example.invalid/b"


def test_fetcher_size_cap_from_content_length(tmp_path: Path) -> None:
    opener = FakeOpener(FakeResponse(b"abc", {"Content-Length": "999"}, URL))
    with pytest.raises(InstallError):
        urllib_fetcher(URL, tmp_path / "a", opener=opener, max_bytes=10)


def test_fetcher_size_cap_on_stream(tmp_path: Path) -> None:
    opener = FakeOpener(FakeResponse(b"x" * 100, {}, URL))
    with pytest.raises(InstallError):
        urllib_fetcher(URL, tmp_path / "a", opener=opener, max_bytes=10)


def test_fetcher_wall_clock_deadline(tmp_path: Path) -> None:
    ticks = iter([0.0, 100.0, 200.0])
    opener = FakeOpener(FakeResponse(b"x" * 100, {}, URL))
    with pytest.raises(InstallError):
        urllib_fetcher(
            URL, tmp_path / "a", opener=opener, deadline_seconds=50, clock=lambda: next(ticks)
        )


def test_fetcher_maps_os_errors(tmp_path: Path) -> None:
    class Boom:
        def open(self, request: urllib.request.Request, *, timeout: float) -> FakeResponse:
            raise OSError("down")

    with pytest.raises(InstallError):
        urllib_fetcher(URL, tmp_path / "a", opener=Boom())


@pytest.mark.parametrize("fail", ["cap", "oserror"])
def test_fetcher_removes_partial_file_on_failure(tmp_path: Path, fail: str) -> None:
    dest = tmp_path / "a"
    if fail == "cap":
        opener = FakeOpener(FakeResponse(b"x" * 100, {}, URL))
        with pytest.raises(InstallError):
            urllib_fetcher(URL, dest, opener=opener, max_bytes=10)
    else:

        class Dies(FakeResponse):
            def read(self, n: int = -1) -> bytes:
                if self._body.tell():
                    raise OSError("reset")
                return self._body.read(3)

        with pytest.raises(InstallError):
            urllib_fetcher(URL, dest, opener=FakeOpener(Dies(b"abcdef", {}, URL)))
    assert not dest.exists()
