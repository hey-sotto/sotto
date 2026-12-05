# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors

"""Importing ``orchestrator.main`` must not open or migrate any durable store.

A development checkout runs ad-hoc scripts and tools that import the app. With
``DATABASE_URL`` unset the default data dir is the owner's live store, so an import
that built the stores would migrate it with whatever migration the checkout holds.
The stores are built by the lifespan (or on first use) instead.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

_PROBE = """
import sys
import orchestrator.main
loaded = "alembic.command" in sys.modules
print("alembic_command_loaded=" + str(loaded))
"""


def _scrubbed_env(home: Path) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith(("SOTTO_", "XDG_"))}
    env.pop("DATABASE_URL", None)
    env["HOME"] = str(home)
    env["XDG_DATA_HOME"] = str(home / "xdg")
    return env


def _mini_env(home: Path) -> dict[str, str]:
    """Env the mini runs with: tools, a sidecar socket, audit retention and recall on."""
    env = _scrubbed_env(home)
    env.update(
        SOTTO_TOOLS_ENABLED="1",
        SOTTO_SIDECAR_SOCKET=str(home / "sidecar.sock"),
        SOTTO_AUDIT_RETENTION="indefinite",
        SOTTO_MEMORY_ENABLED="1",
    )
    return env


@pytest.mark.parametrize("env_for", [_scrubbed_env, _mini_env], ids=["default", "mini"])
def test_import_main_creates_no_database_file(tmp_path: Path, env_for) -> None:
    home = tmp_path / "home"
    home.mkdir()
    result = subprocess.run(
        [sys.executable, "-c", _PROBE],
        env=env_for(home),
        capture_output=True,
        text=True,
        check=False,
        timeout=120,
    )
    assert result.returncode == 0, result.stderr
    created = sorted(str(p.relative_to(home)) for p in home.rglob("*") if p.is_file())
    assert created == [], f"import created files in the data dir: {created}"
    assert "alembic_command_loaded=False" in result.stdout, "import ran migrations"


def test_lazy_builds_once_on_first_use_and_close_before_build_opens_nothing() -> None:
    from orchestrator.lazy import Lazy

    calls: list[int] = []

    class Thing:
        closed = False
        value = 7

        def close(self) -> None:
            self.closed = True

    def build() -> Thing:
        calls.append(1)
        return Thing()

    lazy = Lazy(build)
    lazy.close()
    assert calls == []
    assert lazy.value == 7
    assert lazy.resolve() is lazy.resolve()
    assert calls == [1]
    lazy.close()
    assert lazy.resolve().closed


def test_panic_closes_a_built_memory_engine_without_the_derived_holder(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """With recall on, the memory engine is built through the shared stack.

    ``memory_store`` is a second holder over that stack, and nothing at startup reads
    through it, so its own ``close`` would skip a live engine. The panic closer must
    go through the stack.
    """
    from orchestrator import main, panic
    from orchestrator.lazy import Lazy
    from orchestrator.sql_memory import SqlMemoryStore, build_memory_store

    url = f"sqlite+pysqlite:///{tmp_path / 'mem.db'}"
    stack: Lazy[tuple[object, None]] = Lazy(lambda: (build_memory_store(url), None))
    monkeypatch.setattr(main, "_memory_stack", stack)
    monkeypatch.setattr(main, "memory_store", Lazy(lambda: stack.resolve()[0]))

    closers: list[object] = []
    monkeypatch.setattr(panic, "register_closer", closers.append)
    monkeypatch.setattr(panic, "register_epoch_bumper", lambda _bump: None)
    main._register_panic_teardown()

    real = stack.resolve()[0]
    assert isinstance(real, SqlMemoryStore)
    real.list_memories()  # checks a connection into the pool
    assert real._engine.pool.checkedin() == 1
    assert main.memory_store.built is False

    for close in closers:
        if getattr(close, "__name__", "") == "_close_memory_stack":
            close()
    assert real._engine.pool.checkedin() == 0
