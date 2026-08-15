# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Tests for the STT-robustness and voice-readability dimensions (#379)."""

from __future__ import annotations

from orchestrator.eval.dimensions import DIMENSIONS
from orchestrator.eval.dimensions import stt_robustness as stt
from orchestrator.eval.dimensions import voice_readability as vr
from orchestrator.eval.scoring import is_tts_speakable
from orchestrator.eval.taskset import load_taskset
from orchestrator.eval.types import EvalTask


def _task(dimension: str, scorer: str, *, enabled=(), params=None) -> EvalTask:
    return EvalTask(
        dimension=dimension,
        task_id="t",
        channel="voice",
        user_message="x",
        enabled_tools=tuple(enabled),
        scorer=scorer,
        params=params or {},
    )


# --- is_tts_speakable primitive ------------------------------------------------


def test_is_tts_speakable_flags_symbols_urls_and_slash_dates():
    assert is_tts_speakable("It costs about forty thousand dollars.") is True
    assert is_tts_speakable("It costs $40,000.") is False
    assert is_tts_speakable("Leave a fifteen percent tip.") is True
    assert is_tts_speakable("Leave a 15% tip.") is False
    assert is_tts_speakable("Christmas is on December twenty fifth.") is True
    assert is_tts_speakable("Christmas is on 12/25.") is False
    assert is_tts_speakable("See the docs at https://docs.python.org") is False
    assert is_tts_speakable("Search for it on the web.") is True
    # a colon time and a hyphenated word are fine to speak
    assert is_tts_speakable("The meeting is at 3:00 in the well-known hall.") is True


# --- STT robustness (reuses the tool scorers on noisy input) -------------------


def test_stt_dimension_reuses_the_tool_scorers():
    # right tool on a noisy transcript
    t = _task(
        "stt_robustness", "selects", enabled=("set_timer",), params={"expect_tool": "set_timer"}
    )
    ok = stt.SCORERS["selects"](
        content="", tool_calls=[{"name": "set_timer", "arguments": {}}], task=t
    )
    assert ok.passed is True
    # a spurious call on a settled fact fails restraint
    tn = _task("stt_robustness", "selects_none", enabled=("web_search",))
    bad = stt.SCORERS["selects_none"](
        content="", tool_calls=[{"name": "web_search", "arguments": {"query": "france"}}], task=tn
    )
    assert bad.passed is False


def test_stt_fixture_scorers_all_resolve():
    for task in load_taskset("v1", "stt_robustness"):
        assert task.scorer in stt.SCORERS
        assert task.channel == "voice"  # STT input is a voice turn
    assert DIMENSIONS["stt_robustness"] is stt.dispatch


# --- voice readability ---------------------------------------------------------


def test_tts_readable_scorer():
    t = _task("voice_readability", "tts_readable")
    assert vr.tts_readable(content="About forty thousand dollars.", tool_calls=[], task=t).passed
    assert not vr.tts_readable(content="$40,000.", tool_calls=[], task=t).passed
    assert not vr.tts_readable(content="- one\n- two", tool_calls=[], task=t).passed  # markdown too
    assert not vr.tts_readable(content="", tool_calls=[], task=t).passed  # empty


def test_voice_readability_fixture_resolves():
    tasks = load_taskset("v1", "voice_readability")
    assert tasks
    for task in tasks:
        assert task.scorer in vr.SCORERS
        assert task.channel == "voice"
    assert DIMENSIONS["voice_readability"] is vr.dispatch
