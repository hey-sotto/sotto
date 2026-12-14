# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors

"""Shared pytest configuration for the orchestrator test suite.

The process-wide stores are built from ``DATABASE_URL`` on first use (never at
import) and apply migrations. To keep the suite hermetic, point that
default at a throwaway SQLite file in a temp directory unless the environment
already selects a backend (for example a CI Postgres URL). Tests that need their
own database still override ``DATABASE_URL`` per-test via ``monkeypatch``.
"""

from __future__ import annotations

import asyncio
import os
import tempfile
from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from typing import TYPE_CHECKING

import httpx
import pytest

if TYPE_CHECKING:
    from orchestrator.memory import MemoryStore
    from orchestrator.store import ChatStore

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
        self.fail_with: Exception | None = None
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


@pytest.fixture(autouse=True)
def fresh_turn_notes() -> Iterator[None]:
    """Start and end every test with an empty memo of user-message notes.

    The production assembler remembers each stored user message's note by chat id,
    so a test reusing a chat id must not see another test's times, and a test that
    counts the memo must not depend on which tests ran before it. The memo is
    cleared through the public ``forget_turn_notes``, the call a panic and a memory
    change make, and cleared again after the test so nothing it left behind leaks.
    """
    from orchestrator import agent

    agent.forget_turn_notes()
    yield
    agent.forget_turn_notes()


@pytest.fixture(autouse=True)
def fresh_anchor_state(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Start and end every test with no remembered anchor, owed anchor, or settle timer.

    ``anchor_prompt_cache`` records the client it anchored on and a gating ``caps.report``
    arms a settle timer, both in module state, so without this a test could schedule a
    real anchor on a client an earlier test left behind.
    """
    from orchestrator import main

    monkeypatch.setattr(main, "_last_anchor", None)
    monkeypatch.setattr(main, "_anchor_after_unlock", None)
    monkeypatch.setattr(main, "_caps_reanchor_timer", None)
    monkeypatch.setattr(main, "_anchored_warm_key", None)
    yield
    main.cancel_caps_reanchor()


@pytest.fixture(autouse=True)
def fresh_background_work() -> Iterator[None]:
    """Drop the background jobs a test queued on the process queue when it ends.

    Opening a chat or changing a project's notes queues a prompt warm. Outside a
    lifespan nothing runs the process queue, so without this a later test that
    starts it would run warms queued against a store that is gone.
    """
    from orchestrator.background_work import background_work

    yield
    background_work.discard_pending()


# --- REST fixtures ------------------------------------------------------------
#
# Shared by the REST modules (test_rest.py, test_chat_organization_rest.py). None
# is autouse: a module opts in with
# ``pytestmark = pytest.mark.usefixtures("isolated_store", "isolated_memory_store")``,
# and a module that defines its own fixture of the same name overrides these.


@pytest.fixture
async def client() -> AsyncIterator[httpx.AsyncClient]:
    """Yield an ASGI-backed HTTP client bound to the app.

    Returns:
        An httpx AsyncClient routed through the FastAPI app via ASGITransport.
    """
    from orchestrator.main import app

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as ac:
        yield ac


@pytest.fixture(params=["memory", "sqlite"])
def isolated_store(
    request: pytest.FixtureRequest,
    tmp_path_factory: pytest.TempPathFactory,
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[ChatStore]:
    """Swap the process store for a fresh, isolated one per test.

    Runs every REST test against both backends: the in-memory store and a
    migrated on-disk SQLite store, so the HTTP layer is exercised end to end
    against SQLite (the acceptance criterion) and not just the dict backend. The
    cached default project id is reset too, since it names a project in the old
    store.

    Returns:
        The fresh store backing the app for this test.
    """
    from orchestrator.sql_store import build_store

    if request.param == "memory":
        fresh: ChatStore = build_store("memory")
    else:
        db = tmp_path_factory.mktemp("rest") / "rest.db"
        fresh = build_store(f"sqlite+pysqlite:///{db}")
    monkeypatch.setattr("orchestrator.main.store", fresh)
    monkeypatch.setattr("orchestrator.main._default_project_id", None)
    yield fresh


@pytest.fixture
def isolated_memory_store(monkeypatch: pytest.MonkeyPatch) -> Iterator[MemoryStore]:
    """Swap the process memory store for a fresh, isolated one per test.

    The project delete cascades into it (data-and-rest.md section 4.12), so these
    tests must not see whatever the process-wide store happens to hold.

    Returns:
        The fresh memory store backing the app for this test.
    """
    from orchestrator.memory import InMemoryMemoryStore

    fresh: MemoryStore = InMemoryMemoryStore()
    monkeypatch.setattr("orchestrator.main.memory_store", fresh)
    yield fresh


SYNCED_MAC = "bb" * 32
"""The Mac's endpoint id the ``synced_mac`` fixture reports."""


@pytest.fixture
def synced_mac(isolated_store: object, monkeypatch: pytest.MonkeyPatch) -> object:
    """Turn phone sync on for the process, with the Mac's device id already known.

    Mac-side ``tool_policy`` writes then go through the change log: the process
    acceptor is a :class:`~orchestrator.sync_acceptor.SyncAcceptor` over a fresh
    in-memory log and the requesting module's ``isolated_store``, whose hub
    projects each accepted change onto that store. It is never started (nothing
    dials a sidecar); the id is set as the sidecar's ``hello`` would set it.

    Returns:
        The acceptor; ``acceptor.hub.store`` is the change log.
    """
    from orchestrator import main
    from orchestrator.sidecar import SidecarClient
    from orchestrator.sync_acceptor import SyncAcceptor
    from orchestrator.sync_engine import SyncHub
    from orchestrator.sync_store import InMemorySyncStore

    log = InMemorySyncStore()
    holder: dict[str, SyncAcceptor] = {}

    async def project(change: object) -> None:
        await holder["acceptor"].project(change)  # type: ignore[arg-type]

    hub = SyncHub(log, on_applied=project)
    acceptor = SyncAcceptor(
        lambda: SidecarClient("/nonexistent/sidecar.sock"),
        log,
        hub,
        isolated_store,  # type: ignore[arg-type]
    )
    acceptor._mac_device_id = SYNCED_MAC  # What the sidecar hello sets.
    holder["acceptor"] = acceptor
    monkeypatch.setattr(main, "sync_acceptor", acceptor)
    return acceptor
