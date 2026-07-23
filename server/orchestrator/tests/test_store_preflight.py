# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Fail-closed store startup: refuse to boot when an expected store is missing.

Issue #310 (epic #309, config-and-secrets.md section 8.1). When an operator
places the SQLite store on a separate volume (for example a dedicated encrypted
APFS volume) and sets ``SOTTO_STORE_REQUIRE_EXISTING``, a missing store must be a
loud, non-zero startup error rather than a silently recreated empty store on the
boot disk. The guard checks the store file itself, so it fails closed on both an
absent macOS mount point and an empty (but persistent) Linux mount point. The
default (unset) preserves the zero-config first-run behavior of creating the
store, and the guard lives in ``run_migrations`` so every store builder (chat,
memory, audit, sync) is protected uniformly.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from orchestrator.config import DEFAULT_STORE_REQUIRE_EXISTING, load_store_require_existing
from orchestrator.db import StoreUnavailableError, preflight_store
from orchestrator.sql_audit import SqlAuditLog, build_audit_log
from orchestrator.sql_store import SqlChatStore, build_store


def _sqlite_url(path: Path) -> str:
    return f"sqlite+pysqlite:///{path}"


def test_config_require_existing_defaults_off(monkeypatch: pytest.MonkeyPatch) -> None:
    """With the flag unset, the store is not required to pre-exist (zero-config)."""
    monkeypatch.delenv("SOTTO_STORE_REQUIRE_EXISTING", raising=False)
    assert DEFAULT_STORE_REQUIRE_EXISTING is False
    assert load_store_require_existing() is False


def test_config_require_existing_env_override(monkeypatch: pytest.MonkeyPatch) -> None:
    """An operator arms fail-closed startup with the truthy flag."""
    monkeypatch.setenv("SOTTO_STORE_REQUIRE_EXISTING", "1")
    assert load_store_require_existing() is True


def test_preflight_raises_when_file_absent_and_parent_missing(tmp_path: Path) -> None:
    """A missing store on an absent mount point (macOS eject) fails closed."""
    missing = tmp_path / "unmounted-volume" / "sotto.db"
    with pytest.raises(StoreUnavailableError, match="SOTTO_STORE_REQUIRE_EXISTING"):
        preflight_store(_sqlite_url(missing), require_existing=True)


def test_preflight_raises_when_file_absent_but_parent_present(tmp_path: Path) -> None:
    """A missing store in an empty present directory (Linux mount point) fails closed.

    A Linux mount point is a persistent directory that still exists, empty, when
    nothing is mounted on it. Checking the store file (not just the parent) catches
    this case, which a parent-directory check would wave through.
    """
    empty_mountpoint = tmp_path  # exists, but holds no database file
    with pytest.raises(StoreUnavailableError, match="SOTTO_STORE_REQUIRE_EXISTING"):
        preflight_store(_sqlite_url(empty_mountpoint / "sotto.db"), require_existing=True)


def test_preflight_passes_when_file_present_and_required(tmp_path: Path) -> None:
    """An existing store on a mounted volume is admitted."""
    db_path = tmp_path / "sotto.db"
    db_path.touch()
    preflight_store(_sqlite_url(db_path), require_existing=True)


def test_preflight_noop_when_not_required(tmp_path: Path) -> None:
    """With fail-closed off, a missing store is not an error (it gets created)."""
    missing = tmp_path / "does-not-exist" / "sotto.db"
    preflight_store(_sqlite_url(missing), require_existing=False)


def test_preflight_ignores_memory_url() -> None:
    """An in-memory SQLite URL has no on-disk store to preflight."""
    preflight_store("sqlite+pysqlite:///:memory:", require_existing=True)


def test_preflight_ignores_non_sqlite_url() -> None:
    """A network-backed store (Postgres) is not a local file to preflight."""
    preflight_store("postgresql+psycopg://u:p@h/db", require_existing=True)


def test_build_store_fails_closed_and_creates_nothing(tmp_path: Path) -> None:
    """build_store refuses a missing expected store and writes no boot-disk file."""
    missing_parent = tmp_path / "unmounted-volume"
    db_path = missing_parent / "sotto.db"
    with pytest.raises(StoreUnavailableError):
        build_store(_sqlite_url(db_path), require_existing=True)
    assert not missing_parent.exists()
    assert not db_path.exists()


def test_build_store_fails_closed_on_empty_mountpoint(tmp_path: Path) -> None:
    """An empty present directory (Linux mount point) still creates no store."""
    db_path = tmp_path / "sotto.db"  # tmp_path exists; the db file does not
    with pytest.raises(StoreUnavailableError):
        build_store(_sqlite_url(db_path), require_existing=True)
    assert not db_path.exists()


def test_build_store_resolves_require_existing_from_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With no explicit flag, build_store reads SOTTO_STORE_REQUIRE_EXISTING."""
    monkeypatch.setenv("SOTTO_STORE_REQUIRE_EXISTING", "1")
    db_path = tmp_path / "unmounted-volume" / "sotto.db"
    with pytest.raises(StoreUnavailableError):
        build_store(_sqlite_url(db_path))


def test_build_store_default_still_creates_missing_store(tmp_path: Path) -> None:
    """With the flag off (default), a missing store is created (backward compatible)."""
    db_path = tmp_path / "fresh" / "sotto.db"
    store = build_store(_sqlite_url(db_path))
    assert isinstance(store, SqlChatStore)
    assert db_path.exists()


def test_build_store_reopens_existing_store_when_required(tmp_path: Path) -> None:
    """Initialize once with the flag off, then arm it: reopening succeeds."""
    db_path = tmp_path / "sotto.db"
    build_store(_sqlite_url(db_path))  # first run, flag off, creates the store
    store = build_store(_sqlite_url(db_path), require_existing=True)  # now armed
    assert isinstance(store, SqlChatStore)


def test_sibling_store_builders_fail_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The audit store fails closed too, since the guard lives in run_migrations.

    The chat, memory, audit, and sync stores each call ``run_migrations``; guarding
    there (not on one caller) protects them all uniformly regardless of import
    order or whether they share one ``DATABASE_URL``.
    """
    monkeypatch.setenv("SOTTO_STORE_REQUIRE_EXISTING", "1")
    db_path = tmp_path / "unmounted-volume" / "audit.db"
    with pytest.raises(StoreUnavailableError):
        build_audit_log(_sqlite_url(db_path))
    assert not db_path.exists()


def test_sibling_store_builder_creates_when_not_required(tmp_path: Path) -> None:
    """With the flag off, the audit store is still created on first run."""
    db_path = tmp_path / "audit.db"
    audit = build_audit_log(_sqlite_url(db_path))
    assert isinstance(audit, SqlAuditLog)
    assert db_path.exists()
