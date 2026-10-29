# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""The packaged-baseline JSON codec (#379).

`to_json`/`from_json` round-trip a full `EvalReport`, including every nested
dataclass and its verdict, so a packaged baseline file can be read back exactly
as it was written. `from_json` reads only the current one-model shape: a report
written before #418 (with `tiers_run` and no `verdict`) is refused, and
`scripts/eval_convert_reports.py` converts one.

`SUITE_VERSION` is defined here and re-exported from `orchestrator.eval` so
there is a single source of truth for it; see the `orchestrator.eval`
docstring note.
"""

import dataclasses
import json

from ..model.tags import sanitize_tag as sanitize_tag
from .types import (
    DimensionResult,
    Draw,
    EvalReport,
    JudgeVerdict,
    LatencySample,
    SampleStats,
    TaskResult,
)
from .verdict import ModelVerdict

# Bump when the taskset or scorers change in a way that invalidates baselines.
SUITE_VERSION = "v1"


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
        dataclass (dimensions, tasks, stats, latency samples, verdict).

    Raises:
        KeyError: When a required field is missing, naming the field. A report
            in the pre-#418 shape has no ``verdict`` key and fails here.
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
        verdict = data["verdict"]

        return EvalReport(
            suite_version=data["suite_version"],
            model_tag=data["model_tag"],
            think_modes=list(data["think_modes"]),
            host_label=data["host_label"],
            generated_at=data["generated_at"],
            dimensions=dimensions,
            latency_authoritative=data["latency_authoritative"],
            judge_model=data.get("judge_model"),
            verdict=ModelVerdict(**verdict) if verdict is not None else None,
            notes=list(data.get("notes", [])),
            prompt_notes_used=bool(data.get("prompt_notes_used", False)),
            prompt_notes_sha256=data.get("prompt_notes_sha256"),
        )
    except KeyError as exc:
        raise KeyError(f"baseline missing field: {exc}") from exc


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
        think=t["think"],
        stats=stats,
        latency_p50=latency_p50,
        judged=t.get("judged", False),
        request_type=t.get("request_type", "reflexive"),
        draws=draws,
    )
