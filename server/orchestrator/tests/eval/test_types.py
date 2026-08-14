# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

from orchestrator.eval.types import CellKey, EvalTask, LatencySample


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
    k = CellKey("d", "t", "fast", "off")
    assert {k: 1}[k] == 1
