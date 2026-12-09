# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors

"""Tests for the engine install (#53, spec section 3). No network, no real codesign."""

from __future__ import annotations

import hashlib
import io
import tarfile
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
    install_engine,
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


def good_archive(version: str = VERSION) -> bytes:
    def build(tf: tarfile.TarFile) -> None:
        _add_file(tf, "ollama", _stub(version))
        _add_file(tf, "lib/ollama/libggml.dylib", b"lib", 0o644)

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
    **kw: object,
) -> InstallResult:
    data = good_archive() if data is None else data
    cand = kw.pop("cand", None) or _cand(data)
    return install_engine(
        cand,  # type: ignore[arg-type]
        local_dir=tmp_path,
        fetch=kw.pop("fetch", None) or _fetcher(data),  # type: ignore[arg-type]
        run=run or FakeRunner(),
        free_bytes=kw.pop("free_bytes", _roomy),  # type: ignore[arg-type]
        **kw,  # type: ignore[arg-type]
    )


def test_happy_path_installs_final_dir(tmp_path: Path) -> None:
    result = _install(tmp_path)
    final = tmp_path / f"ollama-{VERSION}"
    assert result.path == final
    assert (final / "bin" / "ollama").is_file()
    assert (final / "lib" / "ollama" / "libggml.dylib").is_file()
    assert not (tmp_path / f"ollama-staging-{VERSION}").exists()
    assert result.signature_state == "ad-hoc"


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


def test_version_must_be_whole_token(tmp_path: Path) -> None:
    run = FakeRunner(version_output="ollama version is 0.41.01\n")
    with pytest.raises(WrongVersion):
        _install(tmp_path, run=run)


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
    result = _install(tmp_path, fetch=_fetcher(b"", calls))
    assert calls == []
    assert result.path == tmp_path / f"ollama-{VERSION}"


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
        lambda tf: _link(tf, "hard", "/etc/passwd", tarfile.LNKTYPE),
        lambda tf: _link(tf, "hard", "../outside", tarfile.LNKTYPE),
        _device,
    ],
    ids=["dotdot", "absolute", "nested-dotdot", "sym-abs", "sym-up", "hard-abs", "hard-up", "dev"],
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
