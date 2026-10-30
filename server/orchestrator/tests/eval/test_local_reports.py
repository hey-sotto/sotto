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


def test_a_subset_run_is_not_saved_and_does_not_replace_a_full_report(tmp_path, make_report):
    tag = "m:1b"
    full = make_report(tag, _COMPLETE)
    subset = make_report(tag, {"safety": 1.0, "tool_selection": 0.2})
    assert save_local_report(full, tmp_path) is not None
    assert save_local_report(subset, tmp_path) is None
    assert load_local_report(tag, tmp_path) == full


def test_a_dot_dot_tag_stays_inside_the_directory(tmp_path, make_report):
    directory = tmp_path / "evaluations"
    path = save_local_report(make_report("..", _COMPLETE), directory)
    assert path is not None and path.parent == directory
    assert load_local_report("..", directory) is not None


def test_a_tag_that_cannot_be_a_filename_returns_none_and_leaves_no_temp(tmp_path, make_report):
    assert save_local_report(make_report("bad\0tag", _COMPLETE), tmp_path) is None
    assert list(tmp_path.iterdir()) == []
    assert load_local_report("bad\0tag", tmp_path) is None


def test_a_bare_tag_and_its_latest_spelling_share_one_report(tmp_path, make_report):
    save_local_report(make_report("org/model", _COMPLETE), tmp_path)
    assert load_local_report("org/model:latest", tmp_path) is not None
    assert [p.name for p in tmp_path.iterdir()] == ["org_model_latest.json"]


def test_two_tags_that_share_a_file_name_never_read_each_others_report(tmp_path, make_report):
    # `org/m:1b` and `org_m:1b` both sanitize to `org_m_1b.json`.
    save_local_report(make_report("org/m:1b", _COMPLETE), tmp_path)
    assert load_local_report("org/m:1b", tmp_path) is not None
    assert load_local_report("org_m:1b", tmp_path) is None
