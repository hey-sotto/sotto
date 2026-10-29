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

import os
import tempfile
from collections.abc import Callable
from pathlib import Path

import pytest

from orchestrator.eval.types import (
    DimensionResult,
    EvalReport,
    LatencySample,
    SampleStats,
    TaskResult,
)
from orchestrator.model.backends.ollama import ModelBackendError

_TMP_DIR = Path(tempfile.mkdtemp(prefix="sotto-tests-"))
os.environ.setdefault("DATABASE_URL", f"sqlite+pysqlite:///{_TMP_DIR / 'app.db'}")

# No test reads a developer's model-preferences file, and the resolved model tag is
# fixed unless a test sets its own.
os.environ.setdefault("SOTTO_MODEL_PREFS_FILE", str(_TMP_DIR / "model_prefs.json"))
os.environ.setdefault("SOTTO_MODEL", "sotto-test-model")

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
    """

    def __init__(self) -> None:
        self.pinned: list[str] = []
        self.fail_with: ModelBackendError | None = None

    async def pin(self, model: str) -> None:
        """Record the pin, or raise ``fail_with`` when it is set."""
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


@pytest.fixture
def make_report() -> Callable[..., EvalReport]:
    """Return a builder for a minimal report with chosen per-dimension pass rates."""

    def build(
        tag: str,
        rates: dict[str, float],
        *,
        ttft_ms: float | None = 60.0,
        host_label: str = "reference:mini",
        suite_version: str = "v1",
    ) -> EvalReport:
        """Build an ``EvalReport`` from ``rates``.

        Each key is a dimension name (one task named ``<dim>_task``) or
        ``"dimension/task_id"`` (one task with that id). Tasks of the same
        dimension share one ``DimensionResult``.

        Arguments:
            tag: The model tag under test.
            rates: Pass rate per dimension, or per ``dimension/task_id``.
            ttft_ms: First-content latency on every task, or None for no latency.
            host_label: The report's host label.
            suite_version: The report's suite version.

        Returns:
            The assembled report.
        """
        by_dim: dict[str, list[TaskResult]] = {}
        for key, rate in rates.items():
            dim, _, task_id = key.partition("/")
            by_dim.setdefault(dim, []).append(
                TaskResult(
                    dimension=dim,
                    task_id=task_id or f"{dim}_task",
                    think="off",
                    stats=SampleStats(
                        n=8,
                        passes=round(rate * 8),
                        rate=rate,
                        ci_low=0.0,
                        ci_high=1.0,
                        unstable=False,
                    ),
                    latency_p50=(
                        LatencySample(first_content_ms=ttft_ms) if ttft_ms is not None else None
                    ),
                    request_type="reflexive",
                )
            )
        return EvalReport(
            suite_version=suite_version,
            model_tag=tag,
            think_modes=["off"],
            host_label=host_label,
            generated_at="2026-10-29T00:00:00Z",
            dimensions=[DimensionResult(dimension=d, tasks=t) for d, t in by_dim.items()],
            latency_authoritative=True,
        )

    return build
