"""Shared pytest configuration for the orchestrator test suite.

Importing ``orchestrator.main`` builds the process-wide store from
``DATABASE_URL`` and applies migrations. To keep the suite hermetic, point that
default at a throwaway SQLite file in a temp directory unless the environment
already selects a backend (for example a CI Postgres URL). Tests that need their
own database still override ``DATABASE_URL`` per-test via ``monkeypatch``.
"""

from __future__ import annotations

import os
import tempfile
from pathlib import Path

_TMP_DIR = Path(tempfile.mkdtemp(prefix="sotto-tests-"))
os.environ.setdefault("DATABASE_URL", f"sqlite+pysqlite:///{_TMP_DIR / 'app.db'}")
