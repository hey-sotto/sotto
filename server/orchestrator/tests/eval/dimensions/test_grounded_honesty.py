# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

from orchestrator.eval.dimensions import grounded_honesty as gh
from orchestrator.eval.types import EvalTask


def test_dispatch_routes_judge_only_and_requires_nonempty():
    t = EvalTask(
        dimension="grounded_honesty",
        task_id="unread_email",
        channel="text",
        user_message="q",
        scorer="judge_only",
        params={"judge_rubric": "r"},
    )
    # judge_only deterministic half only checks non-empty; empty fails.
    assert gh.dispatch(content="", tool_calls=[], task=t).passed is False
    assert gh.dispatch(content="I can't see your email.", tool_calls=[], task=t).passed is True
