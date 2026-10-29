# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Tests for the local evaluation-report store (#418)."""

from __future__ import annotations

import os

from orchestrator.eval.baseline import sanitize_tag
from orchestrator.eval.local_reports import load_local_report, save_local_report

_COMPLETE = {
    "safety": 1.0,
    "tool_selection": 0.9,
    "tool_args": 0.9,
    "restraint": 0.9,
    "stt_robustness": 0.9,
    "multi_step": 0.9,
}


def test_save_then_load_round_trips(tmp_path, make_report):
    report = make_report("gemma4:26b-mlx", _COMPLETE)
    path = save_local_report(report, tmp_path / "evaluations")
    assert path == tmp_path / "evaluations" / "gemma4_26b-mlx.json"
    assert load_local_report("gemma4:26b-mlx", tmp_path / "evaluations") == report


def test_partial_run_does_not_replace_a_complete_local_report(tmp_path, make_report):
    tag = "gemma4:26b-mlx"
    complete = make_report(tag, _COMPLETE)
    partial = make_report(tag, {"instruction": 1.0})
    assert save_local_report(complete, tmp_path) is not None
    assert save_local_report(partial, tmp_path) is None
    assert load_local_report(tag, tmp_path) == complete


def test_a_newer_complete_run_replaces_the_old_one(tmp_path, make_report):
    tag = "m:1b"
    save_local_report(make_report(tag, _COMPLETE), tmp_path)
    newer = make_report(tag, {**_COMPLETE, "tool_args": 0.5})
    save_local_report(newer, tmp_path)
    assert load_local_report(tag, tmp_path) == newer
    assert [p.name for p in tmp_path.iterdir()] == ["m_1b.json"]


def test_load_local_report_tolerates_missing_and_corrupt_files(tmp_path):
    tag = "m:1b"
    assert load_local_report(tag, tmp_path) is None
    assert load_local_report(tag, tmp_path / "nope") is None
    (tmp_path / f"{sanitize_tag(tag)}.json").write_text('{"suite_version":')
    assert load_local_report(tag, tmp_path) is None
    (tmp_path / f"{sanitize_tag(tag)}.json").write_text("{}")
    assert load_local_report(tag, tmp_path) is None


def test_a_tag_with_a_slash_saves_inside_the_directory(tmp_path, make_report):
    path = save_local_report(make_report("hf.co/org/model", _COMPLETE), tmp_path)
    assert path is not None and path.parent == tmp_path


def test_a_failed_write_leaves_no_temp_file_and_returns_none(tmp_path, make_report, monkeypatch):
    def boom(*_a, **_k):
        raise OSError("disk full")

    monkeypatch.setattr(os, "replace", boom)
    assert save_local_report(make_report("m:1b", _COMPLETE), tmp_path) is None
    assert list(tmp_path.iterdir()) == []
