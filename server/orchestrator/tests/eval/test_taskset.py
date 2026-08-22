# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Tests for the versioned task-set loader (#379)."""

import pytest

from orchestrator.eval.taskset import load_taskset


def test_load_taskset_returns_eval_tasks_for_dimension():
    tasks = load_taskset("v1", "single_step")
    assert tasks and all(t.dimension == "single_step" for t in tasks)
    assert all(t.task_id for t in tasks)


def test_single_step_no_longer_has_open_ended_sky_blue():
    ids = {t.task_id for t in load_taskset("v1", "single_step")}
    assert "sky_blue_open_ended" not in ids
    assert "sky_blue_length_voice" in ids  # the fair voice fixture stays


def test_load_taskset_rejects_unknown_tool_reference():
    with pytest.raises(ValueError):
        load_taskset(
            "v1",
            "single_step",
            validate_tools=True,
            _override=[
                {
                    "task_id": "bad",
                    "channel": "text",
                    "user_message": "x",
                    "enabled_tools": ["no_such_tool"],
                }
            ],
        )
