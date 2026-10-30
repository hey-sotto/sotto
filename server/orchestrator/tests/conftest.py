# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Shared pytest configuration for the orchestrator test suite.

Importing ``orchestrator.main`` builds the process-wide store from
``DATABASE_URL`` and applies migrations. To keep the suite hermetic, point that
default at a throwaway SQLite file in a temp directory unless the environment
already selects a backend (for example a CI Postgres URL). Tests that need their
own database still override ``DATABASE_URL`` per-test via ``monkeypatch``.
"""

from __future__ import annotations

import asyncio
import os
import tempfile
from pathlib import Path

import pytest

from orchestrator.model.backends.ollama import ModelBackendError

_TMP_DIR = Path(tempfile.mkdtemp(prefix="sotto-tests-"))
os.environ.setdefault("DATABASE_URL", f"sqlite+pysqlite:///{_TMP_DIR / 'app.db'}")

# No test reads a developer's model-preferences file, and the resolved model tag is
# fixed unless a test sets its own. test_gpu_serving.py treats this stand-in tag as
# unset, so keep the two spellings in step.
os.environ.setdefault("SOTTO_MODEL_PREFS_FILE", str(_TMP_DIR / "model_prefs.json"))
os.environ.setdefault("SOTTO_MODEL", "sotto-test-model:latest")

# The suite drives the ASGI app directly over loopback with no iroh sidecar in front,
# which is exactly the documented sidecar-less local-testing posture (audio.md section
# 2.1). Enable the escape hatch so the mandatory X-Sotto-Peer defense-in-depth check
# does not reject every hermetic request. The dedicated test in test_auth.py flips this
# off to prove the check enforces.
os.environ.setdefault("SOTTO_ALLOW_MISSING_PEER", "1")


class RecordingPinClient:
    """A stand-in model client that records startup pins instead of calling a backend.

    Attributes:
        pinned: The tags passed to ``pin``, in order.
        fail_with: When set, ``pin`` raises it instead of recording.
        gate: When set, ``pin`` waits on it first, so a test can hold a pin open.
    """

    def __init__(self) -> None:
        self.pinned: list[str] = []
        self.fail_with: ModelBackendError | None = None
        self.gate: asyncio.Event | None = None

    async def pin(self, model: str) -> None:
        """Record the pin, or raise ``fail_with`` when it is set."""
        if self.gate is not None:
            await self.gate.wait()
        if self.fail_with is not None:
            raise self.fail_with
        self.pinned.append(model)


@pytest.fixture(autouse=True)
def startup_pin_client(monkeypatch: pytest.MonkeyPatch) -> RecordingPinClient:
    """Keep every lifespan-running test off the real model backend.

    Returns:
        The recording client the startup pin now uses.
    """
    # Imported here: importing ``orchestrator.main`` builds the store, which must wait
    # for the environment defaults above.
    from orchestrator import main

    fake = RecordingPinClient()
    monkeypatch.setattr(main, "_startup_pin_client", lambda: fake)
    return fake


@pytest.fixture(autouse=True)
def fresh_pin_status(monkeypatch: pytest.MonkeyPatch) -> None:
    """Start every test with no recorded model pin, so readiness bodies stay independent."""
    from orchestrator import models_rest

    monkeypatch.setattr(models_rest, "_pin_status", None)
