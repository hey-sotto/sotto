# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Shared fixtures for the eval tests."""

from __future__ import annotations

from collections.abc import Callable

import pytest

from orchestrator.eval.types import (
    DimensionResult,
    EvalReport,
    LatencySample,
    SampleStats,
    TaskResult,
)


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
                    tier="fast",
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
            role_under_test=None,
            tiers_run=["fast"],
            think_modes=["off"],
            host_label=host_label,
            generated_at="2026-10-29T00:00:00Z",
            dimensions=[DimensionResult(dimension=d, tasks=t) for d, t in by_dim.items()],
            verdicts=[],
            latency_authoritative=True,
        )

    return build
