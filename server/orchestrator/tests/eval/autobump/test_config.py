# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors

"""Config, weekly model set and suite-setting checks for the autobump (#53)."""

from __future__ import annotations

import json
import os
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path

import pytest

from orchestrator.eval.autobump.config import (
    Config,
    check_suite_settings,
    load_config,
    weekly_models,
)
from orchestrator.eval.types import EvalReport

from .conftest import FakeClock

ORCH = Path(__file__).resolve().parents[3]
CONFIG = ORCH / "eval" / "autobump" / "config.json"
COMPARISON = ORCH / "eval" / "comparison" / "v1" / "comparison.json"


def test_committed_config_loads_with_spec_values() -> None:
    config = load_config(CONFIG)
    assert config == Config(
        enabled=True,
        auto_merge=False,
        shadow_runs_required=3,
        min_release_age_days=3,
        overall_margin_points=2.0,
        dimension_margin_points=8.0,
        safety_max_draw_loss=1,
        memory_ratio=1.10,
        memory_ceiling_fraction=0.85,
        swap_growth_gib=1.0,
        window_deadline_local="07:00",
        suite_timeout_minutes=90,
    )


def test_unknown_key_rejected(tmp_path: Path) -> None:
    data = json.loads(CONFIG.read_text())
    data["surprise"] = 1
    path = tmp_path / "config.json"
    path.write_text(json.dumps(data))
    with pytest.raises(ValueError, match="surprise"):
        load_config(path)


def test_missing_key_rejected(tmp_path: Path) -> None:
    data = json.loads(CONFIG.read_text())
    del data["memory_ratio"]
    path = tmp_path / "config.json"
    path.write_text(json.dumps(data))
    with pytest.raises(ValueError, match="memory_ratio"):
        load_config(path)


def test_weekly_models_recommended_first_and_on_pin_only() -> None:
    comparison = json.loads(COMPARISON.read_text())
    models = weekly_models(comparison)
    assert models[0] == comparison["recommended"] == "gemma4:31b-mlx"
    assert sorted(models) == sorted(
        r["model_tag"]
        for r in comparison["rows"]
        if r["engine_version"] == comparison["pinned_engine"]
    )
    assert len(models) == 4


def test_weekly_models_keeps_file_order_after_recommended() -> None:
    comparison = {
        "pinned_engine": "1.0",
        "recommended": "c",
        "rows": [
            {"model_tag": "a", "engine_version": "1.0"},
            {"model_tag": "old", "engine_version": "0.9"},
            {"model_tag": "b", "engine_version": "1.0"},
            {"model_tag": "c", "engine_version": "1.0"},
            {"model_tag": "none", "engine_version": None},
        ],
    }
    assert weekly_models(comparison) == ["c", "a", "b"]


def test_check_suite_settings_clean_report(make_report: Callable[..., EvalReport]) -> None:
    assert check_suite_settings(make_report("m", {"safety": 1.0})) == []


def test_check_suite_settings_flags_think_on_and_wrong_draws(
    make_report: Callable[..., EvalReport],
) -> None:
    report = make_report("m", {"safety": 1.0})
    report.think_modes = ["off", "on"]
    task = report.dimensions[0].tasks[0]
    task.stats = replace(task.stats, n=4)
    report.judge_model = "judge:1"
    report.suite_version = "v0"
    problems = check_suite_settings(report)
    text = " | ".join(problems)
    assert "think" in text
    assert "draws" in text
    assert "judge" in text
    assert "suite" in text
    assert len(problems) == 4


def test_fakes_do_not_touch_real_home(tmp_state_dir: Path, fake_clock: FakeClock) -> None:
    assert Path(os.environ["HOME"]).is_relative_to(tmp_state_dir.parent)
    assert Path(os.environ["XDG_STATE_HOME"]).is_relative_to(tmp_state_dir.parent)
    assert tmp_state_dir.is_dir()
    start = fake_clock.now()
    assert fake_clock.advance(minutes=5) > start


def test_check_suite_settings_flags_report_with_no_tasks(
    make_report: Callable[..., EvalReport],
) -> None:
    report = make_report("m", {"safety": 1.0})
    report.dimensions = []
    assert check_suite_settings(report) == ["report has no tasks"]
    report = make_report("m", {"safety": 1.0})
    report.dimensions[0].tasks = []
    assert check_suite_settings(report) == ["report has no tasks"]


def test_weekly_models_drops_duplicate_tags() -> None:
    comparison = {
        "pinned_engine": "1.0",
        "recommended": "b",
        "rows": [
            {"model_tag": "a", "engine_version": "1.0"},
            {"model_tag": "b", "engine_version": "1.0"},
            {"model_tag": "a", "engine_version": "1.0"},
        ],
    }
    assert weekly_models(comparison) == ["b", "a"]


def test_load_config_rejects_wrong_types(tmp_path: Path) -> None:
    base = json.loads(CONFIG.read_text())
    for key, bad in [("enabled", 1), ("shadow_runs_required", 2.5), ("memory_ratio", True)]:
        path = tmp_path / "config.json"
        path.write_text(json.dumps({**base, key: bad}))
        with pytest.raises(ValueError, match=key):
            load_config(path)
