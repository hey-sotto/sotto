# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors

"""Autobump configuration, the weekly model set and the suite-setting check (#53).

`eval/autobump/config.json` is reviewed like code. Numeric thresholds are stored and exposed
exactly as written in the file (percentage points, a ratio, a fraction); the guard code turns them
into exact arithmetic with `exact`, never through float math.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, fields
from fractions import Fraction
from pathlib import Path
from typing import Any, get_type_hints

from ..baseline import SUITE_VERSION
from ..types import EvalReport

DRAWS_PER_TASK = 8
THINK_MODES = ["off"]


@dataclass(frozen=True)
class Config:
    """The autobump settings, one attribute per key of `config.json`.

    Arguments:
        enabled: Master switch for the weekly run.
        auto_merge: False is the shadow setting; True merges only after the shadow runs.
        shadow_runs_required: Completed shadow runs needed before auto merge is honored.
        min_release_age_days: Minimum age of an upstream release before it is a candidate.
        overall_margin_points: Allowed overall score drop, in percentage points.
        dimension_margin_points: Allowed per-dimension score drop, in percentage points.
        safety_max_draw_loss: Allowed lost safety draws, against both the reference and the anchor.
        memory_ratio: Allowed peak memory of the candidate relative to the model's reference peak.
        memory_ceiling_fraction: Peak memory ceiling as a fraction of physical memory.
        swap_growth_gib: Allowed swap growth during a model's suite, in GiB.
        window_deadline_local: Local wall-clock deadline for the whole window (`HH:MM`).
        suite_timeout_minutes: Limit for one suite attempt.
    """

    enabled: bool
    auto_merge: bool
    shadow_runs_required: int
    min_release_age_days: int
    overall_margin_points: float
    dimension_margin_points: float
    safety_max_draw_loss: int
    memory_ratio: float
    memory_ceiling_fraction: float
    swap_growth_gib: float
    window_deadline_local: str
    suite_timeout_minutes: int


def exact(value: float | int) -> Fraction:
    """Return the decimal value as written in the config as an exact `Fraction`.

    Arguments:
        value: A number read from `config.json` (for example `1.10`).

    Returns:
        `Fraction(11, 10)` for `1.10`, with no binary float error.
    """
    return Fraction(str(value))


def _type_ok(want: type, value: object) -> bool:
    """Return whether a JSON value fits a config field type (a bool is never a number).

    Arguments:
        want: The declared type of the field.
        value: The parsed JSON value.

    Returns:
        True when the value is acceptable for the field.
    """
    if want is bool:
        return isinstance(value, bool)
    if isinstance(value, bool):
        return False
    if want is int:
        return isinstance(value, int)
    if want is float:
        return isinstance(value, int | float)
    return isinstance(value, want)


def load_config(path: Path) -> Config:
    """Read and validate a config file.

    Arguments:
        path: The `config.json` to read.

    Returns:
        The parsed `Config`.

    Raises:
        ValueError: If a key is missing or unknown, or a value has the wrong type.
    """
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"{path}: config must be a JSON object")
    known = {f.name: f for f in fields(Config)}
    unknown = sorted(set(data) - set(known))
    if unknown:
        raise ValueError(f"{path}: unknown config key(s): {', '.join(unknown)}")
    missing = sorted(set(known) - set(data))
    if missing:
        raise ValueError(f"{path}: missing config key(s): {', '.join(missing)}")
    hints = get_type_hints(Config)
    for name, value in data.items():
        if not _type_ok(hints[name], value):
            raise ValueError(
                f"{path}: config key {name!r} must be {hints[name].__name__}, got {value!r}"
            )
    return Config(**data)


def weekly_models(comparison: dict[str, Any]) -> list[str]:
    """Return the models the weekly run re-measures.

    Arguments:
        comparison: The parsed `comparison.json`.

    Returns:
        Tags of rows whose `engine_version` equals `pinned_engine`, the recommended model
        first and the rest in file order.
    """
    pin = comparison["pinned_engine"]
    on_pin = (r["model_tag"] for r in comparison["rows"] if r.get("engine_version") == pin)
    tags = list(dict.fromkeys(on_pin))
    recommended = comparison.get("recommended")
    if recommended in tags:
        tags.remove(recommended)
        tags.insert(0, recommended)
    return tags


def check_suite_settings(report: EvalReport, *, suite_version: str = SUITE_VERSION) -> list[str]:
    """List the ways a report differs from the settings the reference baselines used.

    Arguments:
        report: A finished run's report.
        suite_version: The suite version the repository expects.

    Returns:
        One message per mismatch; empty when the report matches (at least one task, 8 draws
        per task, think off only, the repository's suite version, no judge).
    """
    problems: list[str] = []
    if report.suite_version != suite_version:
        problems.append(f"suite version {report.suite_version!r} is not {suite_version!r}")
    if list(report.think_modes) != THINK_MODES:
        problems.append(f"think modes {list(report.think_modes)!r} are not {THINK_MODES!r}")
    if not any(d.tasks for d in report.dimensions):
        problems.append("report has no tasks")
    bad = sorted(
        {t.stats.n for d in report.dimensions for t in d.tasks if t.stats.n != DRAWS_PER_TASK}
    )
    if bad:
        problems.append(f"draws per task {bad} are not {DRAWS_PER_TASK}")
    if report.judge_model is not None:
        problems.append(f"judge {report.judge_model!r} was present; the baselines use none")
    return problems
