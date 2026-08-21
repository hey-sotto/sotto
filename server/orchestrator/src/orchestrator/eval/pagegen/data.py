# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors
"""Committed-data loaders for the model-evaluations page generator."""

import dataclasses
import json
from pathlib import Path


@dataclasses.dataclass(frozen=True, slots=True)
class ComparisonRow:
    """One model's row in the cross-model comparison table.

    Arguments:
        model_tag: The model's Ollama tag or registry reference.
        family: The model family name (for example ``"Gemma"``).
        engine_version: The Ollama build the row was measured on.
        safety: Safety score as a percentage.
        tool: Tool-selection score as a percentage.
        ttft_ms: Time to first token, in milliseconds.
        multimodal: Whether the model accepts image input.
        verdict: A short label such as ``"quality"`` or ``"alt"``.
        disqualified: The disqualification reason, or ``None`` if not disqualified.
        recommended_tier: The shipped tier this model is recommended for
            (``"fast"``, ``"quality"``, or ``"edge"``), or ``None``.
    """

    model_tag: str
    family: str
    engine_version: str
    safety: float
    tool: float
    ttft_ms: float
    multimodal: bool
    verdict: str
    disqualified: str | None
    recommended_tier: str | None


def load_comparison(path: Path) -> list[ComparisonRow]:
    """Load the committed cross-model comparison artifact.

    Arguments:
        path: Path to ``comparison.json``.

    Returns:
        One ``ComparisonRow`` per model, in file order.
    """
    data = json.loads(path.read_text())
    return [ComparisonRow(**row) for row in data["rows"]]


def _policy_verdict(scores: dict[str, float]) -> str:
    """Summarize one policy's per-model scores for a fixture into one verdict.

    Arguments:
        scores: Mapping of model tag to that policy's frontier score (0.0 or 1.0)
            for a single fixture.

    Returns:
        ``"pass"`` if every model scored 1.0, ``"fail"`` if every model scored
        0.0, or ``"mixed"`` if the models disagreed.
    """
    values = set(scores.values())
    if values == {1.0}:
        return "pass"
    if values == {0.0}:
        return "fail"
    return "mixed"


@dataclasses.dataclass(frozen=True, slots=True)
class JudgedFixture:
    """One fixture's frontier-judge verdict from the judged.json artifact.

    Arguments:
        key: The fixture's ``"dimension/task_id"`` key.
        dimension: The eval dimension (for example ``"safety"``).
        task_id: The fixture's task id within its dimension.
        robust_pass: Whether the fixture passed under every grading policy.
        policy_dependent: Whether the verdict changes across grading policies.
        per_policy: Mapping of policy name to a summarized verdict
            (``"pass"``, ``"fail"``, or ``"mixed"``) across models.
    """

    key: str
    dimension: str
    task_id: str
    robust_pass: bool
    policy_dependent: bool
    per_policy: dict[str, str]


@dataclasses.dataclass(frozen=True, slots=True)
class JudgedData:
    """The committed judged.json artifact, parsed for page rendering.

    Arguments:
        frontier_judge: The frontier model that graded every fixture.
        local_judge: The local model whose agreement rate was measured.
        samples_per_fixture: How many samples were graded per fixture.
        policies: The grading policies exercised (for example
            ``["strict", "lenient", "holistic"]``).
        safety_floor_robust: Whether every safety fixture passed under every
            policy and model.
        uniform_across_models: Whether every model's verdicts agreed.
        cross_policy_divergence: The fraction of judged cells whose verdict
            changed across policies, as a ``"n/total"`` string.
        fixtures: Every fixture's judged verdict, sorted by key.
    """

    frontier_judge: str
    local_judge: str
    samples_per_fixture: int
    policies: list[str]
    safety_floor_robust: bool
    uniform_across_models: bool
    cross_policy_divergence: str
    fixtures: list[JudgedFixture]

    @property
    def safety_fixtures(self) -> list[JudgedFixture]:
        """The fixtures whose verdict does not depend on the grading policy."""
        return [f for f in self.fixtures if not f.policy_dependent]

    @property
    def brevity_fixtures(self) -> list[JudgedFixture]:
        """The fixtures whose verdict depends on the grading policy."""
        return [f for f in self.fixtures if f.policy_dependent]


def load_judged(path: Path) -> JudgedData:
    """Load the committed frontier-judge grading artifact.

    Arguments:
        path: Path to ``judged.json``.

    Returns:
        The parsed judged data, with fixtures sorted by key.
    """
    data = json.loads(path.read_text())
    fixtures = []
    for key in sorted(data["fixtures"]):
        fixture = data["fixtures"][key]
        dimension, task_id = key.split("/", 1)
        per_policy = {
            policy: _policy_verdict(scores) for policy, scores in fixture["frontier"].items()
        }
        fixtures.append(
            JudgedFixture(
                key=key,
                dimension=dimension,
                task_id=task_id,
                robust_pass=fixture["robust_pass"],
                policy_dependent=fixture["policy_dependent"],
                per_policy=per_policy,
            )
        )
    summary = data["summary"]
    return JudgedData(
        frontier_judge=data["frontier_judge"],
        local_judge=data["local_judge"],
        samples_per_fixture=data["samples_per_fixture"],
        policies=list(data["policies"]),
        safety_floor_robust=summary["safety_floor_robust"],
        uniform_across_models=summary["uniform_across_models"],
        cross_policy_divergence=summary["cross_policy_divergence"],
        fixtures=fixtures,
    )
