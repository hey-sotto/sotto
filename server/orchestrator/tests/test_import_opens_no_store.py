# SPDX-License-Identifier: AGPL-3.0-or-later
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


def test_import_main_creates_no_database_file(tmp_path: Path) -> None:
    home = tmp_path / "home"
    home.mkdir()
    result = subprocess.run(
        [sys.executable, "-c", _PROBE],
        env=_scrubbed_env(home),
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
    assert lazy.get() is lazy.get()
    assert calls == [1]
    lazy.close()
    assert lazy.get().closed
