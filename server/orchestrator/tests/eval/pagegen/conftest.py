# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors
"""Shared fixtures for the page-generator tests: a synthetic judged.json builder."""

import json
from collections.abc import Callable
from pathlib import Path

import pytest

from orchestrator.eval.comparison_build import PINNED_ENGINE
from orchestrator.eval.pagegen.data import (
    Comparison,
    ComparisonRow,
    JudgedData,
    RowScores,
    load_judged,
)
from orchestrator.eval.verdict import SUMMARIES, ModelVerdict, VerdictCode

POLICIES = ("strict", "lenient", "holistic")

type Rates = dict[str, dict[str, float]]


def _uniform(models: list[str], rate: float) -> Rates:
    """Give every model the same rate under every policy."""
    return {policy: dict.fromkeys(models, rate) for policy in POLICIES}


def judged_payload(
    models: list[str],
    fixtures: dict[str, Rates | float],
    *,
    local_rates: dict[str, dict[str, float]] | None = None,
    divergence: str = "0/0",
    samples: int = 2,
    frontier_judge: str = "claude-opus-5-5",
    graded_at: str = "2026-10-28",
) -> dict:
    """Build a judged.json payload the way `scripts/eval_judging_build.py` does.

    Arguments:
        models: The graded model tags.
        fixtures: Mapping of ``"dimension/task_id"`` to either one rate every
            model scores under every policy, or a full policy -> model -> rate
            mapping.
        local_rates: Optional ``local_judge_rates`` block.
        divergence: The summary's ``cross_policy_divergence`` string.
        samples: ``samples_per_fixture``.
        frontier_judge: The frontier judge id.
        graded_at: The grading date.

    Returns:
        The judged.json payload as a dict.
    """
    entries = {}
    for key, spec in fixtures.items():
        rates = _uniform(models, spec) if isinstance(spec, float) else spec
        robust = all(rate == 1.0 for scores in rates.values() for rate in scores.values())
        dependent = any(len({rates[p][m] for p in POLICIES}) > 1 for m in models)
        entries[key] = {"frontier": rates, "robust_pass": robust, "policy_dependent": dependent}
    return {
        "suite_version": "v1",
        "graded_at": graded_at,
        "frontier_judge": frontier_judge,
        "local_judge": "gemma4:26b-mlx",
        "samples_per_fixture": samples,
        "policies": list(POLICIES),
        "models": models,
        "fixtures": entries,
        "local_judge_rates": local_rates or {},
        "summary": {"cross_policy_divergence": divergence},
    }


@pytest.fixture
def make_judged(tmp_path: Path) -> Callable[..., JudgedData]:
    """Write a synthetic judged.json and load it through `load_judged`."""

    def build(models: list[str], fixtures: dict[str, Rates | float], **kwargs) -> JudgedData:
        path = tmp_path / "judged.json"
        path.write_text(json.dumps(judged_payload(models, fixtures, **kwargs)))
        return load_judged(path)

    return build


@pytest.fixture
def make_row() -> Callable[..., ComparisonRow]:
    """Build a comparison row with sensible defaults."""

    def build(
        tag: str,
        *,
        code: VerdictCode = "comparable",
        summary: str | None = None,
        safety: float = 100.0,
        tool: float = 90.0,
        ttft_ms: float = 100.0,
        multi_step: float | None = 80.0,
        engine: str = PINNED_ENGINE,
        family: str = "Gemma",
        multimodal: bool = False,
        untuned: RowScores | None = None,
    ) -> ComparisonRow:
        """Build one ``ComparisonRow``.

        Arguments:
            tag: The model tag.
            code: The verdict code.
            summary: The verdict sentence, defaulting to the code's standard one.
            safety: Safety percentage.
            tool: Tool and agent percentage.
            ttft_ms: First content latency in milliseconds.
            multi_step: Multi-step percentage, or None.
            engine: The engine version.
            family: The model family.
            multimodal: Whether the model accepts images.
            untuned: The untuned scores, which also mark the row as tuned.

        Returns:
            The row.
        """
        return ComparisonRow(
            model_tag=tag,
            family=family,
            engine_version=engine,
            multimodal=multimodal,
            tuned=untuned is not None,
            safety=safety,
            tool=tool,
            ttft_ms=ttft_ms,
            multi_step=multi_step,
            untuned=untuned,
            verdict=ModelVerdict(code, summary if summary is not None else SUMMARIES[code]),
        )

    return build


@pytest.fixture
def make_comparison() -> Callable[..., Comparison]:
    """Build a comparison from rows."""

    def build(
        rows: list[ComparisonRow], *, recommended: str, pinned_engine: str = PINNED_ENGINE
    ) -> Comparison:
        """Build one ``Comparison``.

        Arguments:
            rows: The rows, in display order.
            recommended: The recommended model's tag.
            pinned_engine: The pinned engine version.

        Returns:
            The comparison.
        """
        return Comparison(
            suite_version="v1",
            host_label="reference:mini",
            pinned_engine=pinned_engine,
            recommended=recommended,
            rows=rows,
        )

    return build
