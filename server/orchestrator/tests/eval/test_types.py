# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

import dataclasses

from orchestrator.eval.types import CellKey, EvalReport, EvalTask, LatencySample, TaskResult


def test_reasoning_onset_tax_is_content_minus_reasoning():
    s = LatencySample(first_content_ms=400.0, reasoning_onset_ms=120.0)
    assert s.reasoning_onset_tax_ms == 280.0


def test_reasoning_onset_tax_none_when_think_off():
    assert LatencySample(first_content_ms=400.0).reasoning_onset_tax_ms is None


def test_reasoning_onset_tax_never_negative():
    s = LatencySample(first_content_ms=100.0, reasoning_onset_ms=120.0)
    assert s.reasoning_onset_tax_ms == 0.0


def test_eval_task_defaults():
    t = EvalTask(dimension="single_step", task_id="capital", channel="text", user_message="hi")
    assert t.enabled_tools == () and t.think_sensitive is True and t.channel == "text"


def test_cellkey_is_frozen_hashable():
    k = CellKey("d", "t", "off")
    assert {k: 1}[k] == 1


def test_report_has_no_tier_fields():
    names = {f.name for f in dataclasses.fields(EvalReport)}
    assert {"role_under_test", "tiers_run", "verdicts"}.isdisjoint(names)
    assert "verdict" in names
    assert "tier" not in {f.name for f in dataclasses.fields(TaskResult)}
    assert "tier" not in {f.name for f in dataclasses.fields(CellKey)}
