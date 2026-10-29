# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors
"""Shared fixtures for the page-generator tests: a synthetic judged.json builder."""

import json
from collections.abc import Callable
from pathlib import Path

import pytest

from orchestrator.eval.pagegen.data import JudgedData, load_judged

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
