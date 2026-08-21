# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors
"""Committed-data loaders for the model-evaluations page generator."""

import dataclasses
import json
from pathlib import Path

from orchestrator.eval import baseline
from orchestrator.eval.types import EvalReport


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


# Known model ids the evaluation pages may need to name in human-readable
# form. The frontier judge is graded by a real service tag (`claude-opus-4-8`)
# which reads fine in a table but not in prose; the mock names it "Claude Opus
# 4.8". Unknown ids fall back to the raw id rather than raising, so a future
# judge model still renders (just less prettily) instead of breaking page
# generation. Shared by the summary and methodology renderers.
_JUDGE_DISPLAY_NAMES = {
    "claude-opus-4-8": "Claude Opus 4.8",
    "Claude Code Opus 4.8": "Claude Opus 4.8",
}


def judge_display_name(model_id: str) -> str:
    """Map a judge model id to its human display name.

    Arguments:
        model_id: The judge's raw model id or tag (for example
            ``"claude-opus-4-8"``).

    Returns:
        The curated display name, or `model_id` unchanged if it names no
        known judge.
    """
    return _JUDGE_DISPLAY_NAMES.get(model_id, model_id)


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
        models: The model tags graded, in file order.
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
    models: list[str]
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
        models=list(data["models"]),
        safety_floor_robust=summary["safety_floor_robust"],
        uniform_across_models=summary["uniform_across_models"],
        cross_policy_divergence=summary["cross_policy_divergence"],
        fixtures=fixtures,
    )


def load_baselines(dir: Path) -> list[EvalReport]:
    """Load every packaged baseline report from a baselines directory.

    Arguments:
        dir: Path to a baselines directory (for example
            ``eval/baselines/v1``).

    Returns:
        One ``EvalReport`` per baseline file, in sorted file-name order. The
        cross-model comparison artifact lives in its own ``comparison/v1``
        directory, not here, so every ``*.json`` in ``dir`` is a baseline.
    """
    reports = []
    for path in sorted(dir.glob("*.json")):
        reports.append(baseline.from_json(path.read_text()))
    return reports


def dimension_percent(report: EvalReport, dimension: str) -> float | None:
    """Compute one dimension's mean pass rate as a percentage.

    Arguments:
        report: The evaluation report to read.
        dimension: The dimension name to look up (for example ``"safety"``).

    Returns:
        The mean of each task's ``stats.rate * 100`` over the dimension's
        tasks, or ``None`` if the report carries no results for that
        dimension.
    """
    for dim in report.dimensions:
        if dim.dimension == dimension:
            if not dim.tasks:
                return None
            return sum(task.stats.rate * 100 for task in dim.tasks) / len(dim.tasks)
    return None


@dataclasses.dataclass(frozen=True, slots=True)
class TaskExample:
    """One example task drawn from a taskset, for the methodology page.

    Arguments:
        user_message: The user's turn content.
        enabled_tools: Tool names enabled for the turn.
        scorer: The name of the scorer used to judge draws of this task.
        params: Extra scorer-specific parameters (may hold ``judge_rubric``).
    """

    user_message: str
    enabled_tools: list[str]
    scorer: str
    params: dict


@dataclasses.dataclass(frozen=True, slots=True)
class DimensionTaskset:
    """One evaluation dimension's taskset, summarized for the methodology page.

    Arguments:
        dimension: The evaluation dimension's name.
        request_type: The kind of ask this dimension's tasks represent, or
            ``None`` when the taskset does not declare one.
        examples: A handful of representative tasks from the taskset.
        scorers: The distinct scorer names used across the taskset's tasks,
            in first-seen order.
    """

    dimension: str
    request_type: str | None
    examples: list[TaskExample]
    scorers: list[str]


_TASKSET_EXAMPLE_COUNT = 2


def load_tasksets(dir: Path) -> dict[str, DimensionTaskset]:
    """Load every taskset file into a summary keyed by dimension.

    Arguments:
        dir: Path to a tasksets directory (for example
            ``src/orchestrator/eval/tasksets/v1``).

    Returns:
        A mapping of dimension name to its ``DimensionTaskset``, built from
        every ``*.json`` file in the directory.
    """
    tasksets = {}
    for path in sorted(dir.glob("*.json")):
        data = json.loads(path.read_text())
        tasks = data["tasks"]
        scorers = list(dict.fromkeys(task["scorer"] for task in tasks if task.get("scorer")))
        examples = [
            TaskExample(
                user_message=task["user_message"],
                enabled_tools=list(task.get("enabled_tools", [])),
                scorer=task.get("scorer", ""),
                params=dict(task.get("params", {})),
            )
            for task in tasks[:_TASKSET_EXAMPLE_COUNT]
        ]
        dimension = data["dimension"]
        tasksets[dimension] = DimensionTaskset(
            dimension=dimension,
            request_type=data.get("request_type"),
            examples=examples,
            scorers=scorers,
        )
    return tasksets


def judge_rubric(taskset_dir: Path, dimension: str, task_id: str) -> str:
    """Look up one task's judge rubric text from its taskset file.

    Arguments:
        taskset_dir: Path to a tasksets directory (for example
            ``src/orchestrator/eval/tasksets/v1``).
        dimension: The dimension whose taskset file (``<dimension>.json``)
            holds the task.
        task_id: The task's identifier within its dimension.

    Returns:
        The task's ``params["judge_rubric"]`` text.

    Raises:
        KeyError: If the task has no ``judge_rubric`` in its params.
        StopIteration: If no task with that id exists in the taskset.
    """
    data = json.loads((taskset_dir / f"{dimension}.json").read_text())
    task = next(task for task in data["tasks"] if task["task_id"] == task_id)
    return task["params"]["judge_rubric"]
