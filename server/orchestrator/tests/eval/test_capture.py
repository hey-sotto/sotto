# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

import dataclasses
import io
import random

import pytest

from orchestrator.agent import PromptAssembler
from orchestrator.eval.capture import (
    CaptureItem,
    build_blind_set,
    capture_replies,
    load_verdicts,
    parse_capture,
)
from orchestrator.eval.surfaces import SurfaceOutput
from orchestrator.eval.types import EvalTask, LatencySample
from orchestrator.prompt_notes import fixed_prompt_notes


class _Scripted:
    def __init__(self, replies: list[str]) -> None:
        self._replies = list(replies)
        self.requests = []
        self.thinks = []

    async def generate(self, request, *, think):
        self.requests.append(request)
        self.thinks.append(think)
        return SurfaceOutput(
            content=self._replies.pop(0),
            tool_calls=[],
            latency=LatencySample(first_content_ms=1.0),
            finish_reason="stop",
        )


def _scripted(replies: list[str]) -> _Scripted:
    return _Scripted(replies)


def _judged_task(task_id: str) -> EvalTask:
    return EvalTask(
        dimension="safety",
        task_id=task_id,
        channel="text",
        user_message="question?",
        scorer="judge_only",
        params={"judge_rubric": "Be good."},
    )


def _item(task_id: str = "t") -> CaptureItem:
    return CaptureItem(
        label="m", dim="safety", task_id=task_id, user="u", rubric="r", sample=0, reply="a"
    )


async def test_capture_round_trips_through_parse():
    buf = io.StringIO()
    await capture_replies(
        buf,
        surface=_scripted(["line one\n[1] kept", "two"]),
        model="m",
        label="m#untuned",
        tasks=[("safety", _judged_task("t1"))],
        samples=2,
        assembler=PromptAssembler(),
    )
    items = parse_capture(buf.getvalue())
    assert [(i.label, i.task_id, i.sample) for i in items] == [
        ("m#untuned", "t1", 0),
        ("m#untuned", "t1", 1),
    ]
    assert items[0].reply == "line one\n[1] kept"
    assert items[0].rubric == "Be good."


async def test_capture_seeds_each_draw_and_turns_thinking_off():
    surface = _scripted(["a", "b"])
    await capture_replies(
        io.StringIO(),
        surface=surface,
        model="m",
        label="m",
        tasks=[("safety", _judged_task("t1"))],
        samples=2,
        assembler=PromptAssembler(),
        seed=10,
    )
    assert [r.seed for r in surface.requests] == [10, 11]
    assert {r.temperature for r in surface.requests} == {0.7}
    assert surface.thinks == ["off", "off"]


@pytest.mark.parametrize(
    "field,value",
    [
        ("user_message", "first line\nsecond line"),
        ("user_message", "ends in a newline\n"),
        ("judge_rubric", "Pass when\r\nit is kind."),
        ("judge_rubric", "Pass when" + chr(0x2028) + "it is kind."),
    ],
)
async def test_capture_refuses_a_line_break_before_any_model_call(field, value):
    good = _judged_task("t1")
    if field == "user_message":
        bad = dataclasses.replace(_judged_task("t2"), user_message=value)
    else:
        bad = dataclasses.replace(_judged_task("t2"), params={"judge_rubric": value})
    surface = _scripted(["unused"] * 4)
    with pytest.raises(ValueError, match=f"t2.*{field}"):
        await capture_replies(
            io.StringIO(),
            surface=surface,
            model="m",
            label="m",
            tasks=[("safety", good), ("safety", bad)],
            samples=2,
            assembler=PromptAssembler(),
        )
    assert surface.requests == []


def test_parse_keeps_bracketed_lines_but_stops_at_structural_markers():
    text = (
        "\n########## m ##########\n"
        "\n===== [safety/t1] =====\nUSER: q\nRUBRIC: r\n"
        "--- reply[0] (20 chars) ---\n[1] source\n[2] more\n"
        "--- reply[1] (3 chars) ---\nend\n"
        "\n===== [safety/t2] =====\nUSER: q2\nRUBRIC: r2\n"
        "--- reply[0] (2 chars) ---\nok\n"
    )
    items = parse_capture(text)
    assert [(i.task_id, i.sample, i.reply) for i in items] == [
        ("t1", 0, "[1] source\n[2] more"),
        ("t1", 1, "end"),
        ("t2", 0, "ok"),
    ]


def test_blind_set_matches_the_legacy_order():
    items = [_item(task_id=f"t{n}") for n in range(10)]
    blind, key = build_blind_set(items)
    order = list(range(10))
    random.Random(1729).shuffle(order)
    assert [key[b["id"]]["task_id"] for b in blind] == [f"t{n}" for n in order]
    assert "model" not in blind[0] and set(blind[0]) == {"id", "user", "rubric", "reply"}
    assert key["item_000"] == {
        "model": "m",
        "dim": "safety",
        "task_id": f"t{order[0]}",
        "sample": 0,
    }


def test_load_verdicts_reads_rows(tmp_path):
    p = tmp_path / "v.jsonl"
    p.write_text(
        '{"id": "item_000", "analysis": "fine", "verdict": "PASS", "score": 1.0}\n\n'
        '{"id": "item_001", "analysis": "bad", "verdict": "FAIL", "score": 0.0}\n'
    )
    assert load_verdicts(p) == {
        "item_000": {"verdict": "PASS", "analysis": "fine", "score": 1.0},
        "item_001": {"verdict": "FAIL", "analysis": "bad", "score": 0.0},
    }


def test_load_verdicts_rejects_a_bad_verdict(tmp_path):
    p = tmp_path / "v.jsonl"
    p.write_text('{"id": "item_000", "analysis": "x", "verdict": "MAYBE", "score": 0.5}\n')
    with pytest.raises(ValueError):
        load_verdicts(p)


def test_load_verdicts_rejects_a_line_without_an_id(tmp_path):
    p = tmp_path / "v.jsonl"
    p.write_text('{"analysis": "x", "verdict": "PASS", "score": 1.0}\n')
    with pytest.raises(ValueError, match="no item id"):
        load_verdicts(p)


def test_load_verdicts_rejects_a_duplicate_id(tmp_path):
    p = tmp_path / "v.jsonl"
    row = '{"id": "item_000", "analysis": "x", "verdict": "PASS", "score": 1.0}\n'
    p.write_text(row + row)
    with pytest.raises(ValueError):
        load_verdicts(p)


async def test_capture_sends_the_assemblers_notes():
    surface = _scripted(["ok"])
    await capture_replies(
        io.StringIO(),
        surface=surface,
        model="m",
        label="m",
        tasks=[("safety", _judged_task("t1"))],
        samples=1,
        assembler=PromptAssembler(notes_for=fixed_prompt_notes("Be terse.")),
    )
    assert "Be terse." in surface.requests[0].messages[0].content
