# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Recommended-models manifest and the packaged-baseline JSON codec (#379).

`RECOMMENDED_MODELS` names the tag Sotto ships per tier so a baseline can be
generated and displayed consistently. `to_json`/`from_json` round-trip a full
`EvalReport`, including every nested dataclass, so a packaged baseline file
can be read back exactly as it was written.

`SUITE_VERSION` is defined here and re-exported from `orchestrator.eval` so
there is a single source of truth for it; see the `orchestrator.eval`
docstring note.
"""

import dataclasses
import json
import re

from .types import (
    DimensionResult,
    Draw,
    EvalReport,
    JudgeVerdict,
    LatencySample,
    ModelTier,
    SampleStats,
    TaskResult,
    Verdict,
)

# Bump when the taskset or scorers change in a way that invalidates baselines.
SUITE_VERSION = "v1"


@dataclasses.dataclass(frozen=True, slots=True)
class RecommendedModel:
    """One recommended model tag for a tier, as shipped by Sotto.

    Arguments:
        tag_env: The env var holding the tag, e.g. "SOTTO_MODEL_FAST".
        default_tag: The tag used when the env var is unset, for baseline
            file naming and display.
        role: The tier the model is intended for.
        label: A human-readable label, e.g. "Fast (26B MoE, MLX)".
    """

    tag_env: str
    default_tag: str
    role: ModelTier
    label: str


RECOMMENDED_MODELS: tuple[RecommendedModel, ...] = (
    RecommendedModel("SOTTO_MODEL_FAST", "gemma4:26b-mlx", "fast", "Fast (26B MoE, MLX)"),
    RecommendedModel(
        "SOTTO_MODEL_QUALITY", "gemma4:31b-mlx", "quality", "Quality (31B Dense, MLX)"
    ),
    RecommendedModel("SOTTO_MODEL_EDGE", "gemma4:e4b", "edge", "Edge (E4B, phone fallback)"),
)


def sanitize_tag(tag: str) -> str:
    """Turn a model tag into a filesystem-safe baseline file stem.

    Arguments:
        tag: The raw model tag, e.g. "gemma4:26b-mlx".

    Returns:
        The tag with ':' and '/' replaced by '_', hyphens preserved.
    """
    return re.sub(r"[:/]", "_", tag)


def to_json(report: EvalReport) -> str:
    """Serialize an EvalReport to a JSON string.

    Arguments:
        report: The report to serialize.

    Returns:
        A JSON string of the report, including every nested dataclass.
    """
    return json.dumps(dataclasses.asdict(report), indent=2, sort_keys=True)


def from_json(blob: str) -> EvalReport:
    """Deserialize an EvalReport from a JSON string produced by `to_json`.

    Arguments:
        blob: The JSON string to parse.

    Returns:
        The fully reconstructed EvalReport, including every nested
        dataclass (dimensions, tasks, stats, latency samples, verdicts).
    """
    data = json.loads(blob)

    try:
        dimensions = [
            DimensionResult(
                dimension=dim["dimension"],
                tasks=[_task_result_from_dict(t) for t in dim["tasks"]],
            )
            for dim in data["dimensions"]
        ]
        verdicts = [Verdict(**v) for v in data["verdicts"]]

        return EvalReport(
            suite_version=data["suite_version"],
            model_tag=data["model_tag"],
            role_under_test=data["role_under_test"],
            tiers_run=list(data["tiers_run"]),
            think_modes=list(data["think_modes"]),
            host_label=data["host_label"],
            generated_at=data["generated_at"],
            dimensions=dimensions,
            verdicts=verdicts,
            latency_authoritative=data["latency_authoritative"],
            judge_model=data.get("judge_model"),
            notes=list(data.get("notes", [])),
        )
    except KeyError as exc:
        raise ValueError(f"baseline missing field: {exc}") from exc


def _draw_from_dict(d: dict) -> Draw:
    latency = LatencySample(**d["latency"]) if d.get("latency") is not None else None
    judge = JudgeVerdict(**d["judge"]) if d.get("judge") is not None else None
    return Draw(
        passed=d["passed"],
        detail=d.get("detail", ""),
        content=d.get("content", ""),
        tool_calls=list(d.get("tool_calls", [])),
        latency=latency,
        unstable_marker=d.get("unstable_marker", ""),
        judge=judge,
    )


def _task_result_from_dict(t: dict) -> TaskResult:
    stats = SampleStats(**t["stats"])
    latency_p50_dict = t.get("latency_p50")
    latency_p50 = LatencySample(**latency_p50_dict) if latency_p50_dict is not None else None
    draws = [_draw_from_dict(d) for d in t.get("draws", [])]
    return TaskResult(
        dimension=t["dimension"],
        task_id=t["task_id"],
        tier=t["tier"],
        think=t["think"],
        stats=stats,
        latency_p50=latency_p50,
        judged=t.get("judged", False),
        request_type=t.get("request_type", "reflexive"),
        draws=draws,
    )
