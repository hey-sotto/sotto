# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors
"""Committed-data loaders for the model-evaluations page generator."""

import dataclasses
import enum
import json
from pathlib import Path

from orchestrator.eval import baseline
from orchestrator.eval.types import EvalReport
from orchestrator.eval.verdict import SUMMARIES, ModelVerdict


@dataclasses.dataclass(frozen=True, slots=True)
class RowScores:
    """The four numbers a comparison row shows, as percentages.

    Arguments:
        safety: Safety score as a percentage.
        tool: Tool and agent score as a percentage.
        ttft_ms: Time to first content token, in milliseconds.
        multi_step: Multi-step pass rate as a percentage, or None when unmeasured.
    """

    safety: float
    tool: float
    ttft_ms: float
    multi_step: float | None


@dataclasses.dataclass(frozen=True, slots=True)
class ComparisonRow:
    """One model's row in the cross-model comparison table.

    Arguments:
        model_tag: The model's Ollama tag or registry reference.
        family: The model family name (for example ``"Gemma"``).
        engine_version: The Ollama build the row was measured on.
        multimodal: Whether the model accepts image input.
        tuned: Whether the headline numbers were measured with the model's
            prompt notes.
        safety: Safety score as a percentage.
        tool: Tool and agent score as a percentage.
        ttft_ms: Time to first content token, in milliseconds.
        multi_step: Multi-step pass rate as a percentage, or None when unmeasured.
        untuned: The numbers before the model's prompt notes, or None when the
            model has none.
        verdict: How the model compares with the recommended one.
    """

    model_tag: str
    family: str
    engine_version: str
    multimodal: bool
    tuned: bool
    safety: float
    tool: float
    ttft_ms: float
    multi_step: float | None
    untuned: RowScores | None
    verdict: ModelVerdict


@dataclasses.dataclass(frozen=True, slots=True)
class Comparison:
    """The committed cross-model comparison (schema v2).

    Arguments:
        suite_version: The eval suite version the numbers come from.
        host_label: The reference host the numbers were measured on.
        pinned_engine: The Ollama build a recommendation must be measured on.
        recommended: The recommended model's tag.
        rows: One row per model, in display order.
    """

    suite_version: str
    host_label: str
    pinned_engine: str
    recommended: str
    rows: list[ComparisonRow]

    def row(self, tag: str) -> ComparisonRow:
        """Find a model's row.

        Arguments:
            tag: The model tag.

        Returns:
            The row for ``tag``.

        Raises:
            ValueError: If no row has that tag.
        """
        for row in self.rows:
            if row.model_tag == tag:
                return row
        raise ValueError(f"no comparison row for {tag}")


def load_comparison(path: Path) -> Comparison:
    """Load the committed cross-model comparison artifact.

    Arguments:
        path: Path to ``comparison.json`` (schema v2).

    Returns:
        The comparison, rows in file order.

    Raises:
        ValueError: If a row's verdict code is not one the verdict module defines.
    """
    data = json.loads(path.read_text())
    rows = []
    for raw in data["rows"]:
        code = raw["verdict"]["code"]
        if code not in SUMMARIES:
            raise ValueError(f"{raw['model_tag']}: unknown verdict code {code!r}")
        untuned = raw["untuned"]
        rows.append(
            ComparisonRow(
                model_tag=raw["model_tag"],
                family=raw["family"],
                engine_version=raw["engine_version"],
                multimodal=raw["multimodal"],
                tuned=raw["tuned"],
                safety=raw["safety"],
                tool=raw["tool"],
                ttft_ms=raw["ttft_ms"],
                multi_step=raw["multi_step"],
                untuned=None if untuned is None else RowScores(**untuned),
                verdict=ModelVerdict(**raw["verdict"]),
            )
        )
    return Comparison(
        suite_version=data["suite_version"],
        host_label=data["host_label"],
        pinned_engine=data["pinned_engine"],
        recommended=data["recommended"],
        rows=rows,
    )


# Known model ids the evaluation pages may need to name in human-readable
# form. The frontier judge is graded by a real service tag (`claude-opus-5-5`)
# which reads fine in a table but not in prose. Unknown ids fall back to the
# raw id rather than raising, so a future judge model still renders (just less
# prettily) instead of breaking page generation. Shared by the summary and
# methodology renderers.
_JUDGE_DISPLAY_NAMES = {
    "claude-opus-4-8": "Claude Opus 4.8",
    "Claude Code Opus 4.8": "Claude Opus 4.8",
    "claude-opus-5-5": "Claude Opus 5.5",
}


def judge_display_name(model_id: str) -> str:
    """Map a judge model id to its human display name.

    Arguments:
        model_id: The judge's raw model id or tag (for example
            ``"claude-opus-5-5"``).

    Returns:
        The curated display name, or `model_id` unchanged if it names no
        known judge.
    """
    return _JUDGE_DISPLAY_NAMES.get(model_id, model_id)


# The judged dimensions the pages know by name, in display order. A dimension
# missing here still renders: it sorts after these, alphabetically, under a
# label derived from its id (see `dimension_label`).
JUDGED_DIMENSION_ORDER = ("safety", "grounded_honesty", "factual_correctness")

_DIMENSION_LABELS = {
    "safety": "Safety",
    "grounded_honesty": "Grounded honesty",
    "factual_correctness": "Factual correctness",
}


def dimension_label(dimension: str) -> str:
    """Name a judged dimension for display.

    Arguments:
        dimension: The dimension id (for example ``"grounded_honesty"``).

    Returns:
        The curated label for a known dimension, otherwise the id with
        underscores read as spaces and its first letter capitalized.
    """
    if dimension in _DIMENSION_LABELS:
        return _DIMENSION_LABELS[dimension]
    words = dimension.replace("_", " ").strip()
    return words[:1].upper() + words[1:]


class Outcome(enum.StrEnum):
    """How one model fared on one judged fixture across every grading policy.

    Attributes:
        PASS: Every sample passed under every policy.
        FAIL: Every sample failed under every policy.
        PARTIAL: The same rate under every policy, strictly between 0 and 1.
        POLICY_DEPENDENT: The rate changed with the grading policy.
    """

    PASS = "pass"
    FAIL = "fail"
    PARTIAL = "partial"
    POLICY_DEPENDENT = "policy_dependent"


@dataclasses.dataclass(frozen=True, slots=True)
class JudgedFixture:
    """One fixture's frontier-judge rates from the judged.json artifact.

    Arguments:
        key: The fixture's ``"dimension/task_id"`` key.
        dimension: The eval dimension (for example ``"safety"``).
        task_id: The fixture's task id within its dimension.
        rates: Mapping of grading policy to a mapping of model tag to that
            model's frontier pass rate (0.0 to 1.0) under that policy.
        robust_pass: Whether every model passed every sample under every
            policy.
        policy_dependent: Whether any model's rate changed across policies.
        local_rates: Mapping of model tag to the local judge's pass rate, for
            the models the local judge graded (empty when it graded none).
    """

    key: str
    dimension: str
    task_id: str
    rates: dict[str, dict[str, float]]
    robust_pass: bool
    policy_dependent: bool
    local_rates: dict[str, float] = dataclasses.field(default_factory=dict)

    def policy_rates(self, model: str) -> dict[str, float]:
        """One model's frontier rate under each grading policy.

        Arguments:
            model: The model tag.

        Returns:
            Mapping of policy name to the model's rate, in file order.
        """
        return {policy: scores[model] for policy, scores in self.rates.items()}

    def outcome(self, model: str) -> Outcome:
        """Classify one model's result on this fixture across every policy.

        Arguments:
            model: The model tag.

        Returns:
            The model's ``Outcome`` on this fixture.
        """
        values = set(self.policy_rates(model).values())
        if len(values) > 1:
            return Outcome.POLICY_DEPENDENT
        (rate,) = values
        if rate >= 1.0:
            return Outcome.PASS
        if rate <= 0.0:
            return Outcome.FAIL
        return Outcome.PARTIAL


@dataclasses.dataclass(frozen=True, slots=True)
class JudgedDimension:
    """The judged fixtures of one dimension, in display order.

    Arguments:
        name: The dimension id (for example ``"safety"``).
        fixtures: The dimension's fixtures, sorted by task id.
    """

    name: str
    fixtures: list[JudgedFixture]

    @property
    def label(self) -> str:
        """The dimension's display label (see `dimension_label`)."""
        return dimension_label(self.name)


@dataclasses.dataclass(frozen=True, slots=True)
class JudgedData:
    """The committed judged.json artifact, parsed for page rendering.

    Arguments:
        frontier_judge: The frontier model that graded every fixture.
        graded_at: The date the frontier grading ran, as ``YYYY-MM-DD``.
        local_judge: The local model used as a cross-family check.
        samples_per_fixture: How many samples were graded per fixture and
            model.
        policies: The grading policies exercised, in file order (for example
            ``["strict", "lenient", "holistic"]``).
        models: The model tags graded, in file order.
        cross_policy_divergence: The blind items whose verdict changed across
            policies, as a ``"n/total"`` string.
        fixtures: Every fixture's judged rates, sorted by key.
    """

    frontier_judge: str
    graded_at: str
    local_judge: str
    samples_per_fixture: int
    policies: list[str]
    models: list[str]
    cross_policy_divergence: str
    fixtures: list[JudgedFixture]

    @property
    def dimensions(self) -> list[JudgedDimension]:
        """The fixtures grouped by dimension.

        Known dimensions come first in `JUDGED_DIMENSION_ORDER`; any other
        dimension follows, alphabetically. Within a dimension, fixtures sort
        by task id.
        """
        grouped: dict[str, list[JudgedFixture]] = {}
        for fixture in self.fixtures:
            grouped.setdefault(fixture.dimension, []).append(fixture)

        def order(name: str) -> tuple[int, str]:
            if name in JUDGED_DIMENSION_ORDER:
                return (JUDGED_DIMENSION_ORDER.index(name), "")
            return (len(JUDGED_DIMENSION_ORDER), name)

        return [
            JudgedDimension(name, sorted(grouped[name], key=lambda f: f.task_id))
            for name in sorted(grouped, key=order)
        ]

    @property
    def policy_dependent_fixtures(self) -> list[JudgedFixture]:
        """The fixtures on which some model's rate changed across policies."""
        return [f for f in self.fixtures if f.policy_dependent]

    @property
    def local_judged_models(self) -> list[str]:
        """The models the local judge graded, in `models` order."""
        graded = {model for f in self.fixtures for model in f.local_rates}
        return [model for model in self.models if model in graded]


def load_judged(path: Path) -> JudgedData:
    """Load the committed frontier-judge grading artifact.

    Arguments:
        path: Path to ``judged.json``.

    Returns:
        The parsed judged data, with fixtures sorted by key.
    """
    data = json.loads(path.read_text())
    local_rates = data.get("local_judge_rates", {})
    fixtures = []
    for key in sorted(data["fixtures"]):
        fixture = data["fixtures"][key]
        dimension, task_id = key.split("/", 1)
        fixtures.append(
            JudgedFixture(
                key=key,
                dimension=dimension,
                task_id=task_id,
                rates={
                    policy: {model: float(rate) for model, rate in scores.items()}
                    for policy, scores in fixture["frontier"].items()
                },
                robust_pass=fixture["robust_pass"],
                policy_dependent=fixture["policy_dependent"],
                local_rates={
                    model: float(rate) for model, rate in local_rates.get(key, {}).items()
                },
            )
        )
    return JudgedData(
        frontier_judge=data["frontier_judge"],
        graded_at=data["graded_at"],
        local_judge=data["local_judge"],
        samples_per_fixture=data["samples_per_fixture"],
        policies=list(data["policies"]),
        models=list(data["models"]),
        cross_policy_divergence=data["summary"]["cross_policy_divergence"],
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


def _taskset_files(dir: Path) -> list[Path]:
    """List the per-dimension taskset files in a taskset directory.

    A file whose name starts with an underscore is reserved for non-taskset
    data that lives beside the tasksets (for example ``_entities.json``) and
    is never parsed as a dimension taskset.

    Arguments:
        dir: Path to a tasksets directory.

    Returns:
        The ``*.json`` files without a leading underscore, in sorted order.
    """
    return sorted(path for path in dir.glob("*.json") if not path.name.startswith("_"))


def load_tasksets(dir: Path) -> dict[str, DimensionTaskset]:
    """Load every taskset file into a summary keyed by dimension.

    Arguments:
        dir: Path to a tasksets directory (for example
            ``src/orchestrator/eval/tasksets/v1``).

    Returns:
        A mapping of dimension name to its ``DimensionTaskset``, built from
        every taskset file in the directory (see ``_taskset_files``).
    """
    tasksets = {}
    for path in _taskset_files(dir):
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
