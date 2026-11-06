# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Tests for the bounded memo of each user message's per-turn note."""

from __future__ import annotations

import threading

import pytest

from orchestrator.turn_notes import TurnNoteMemo, turn_note_key


def test_a_key_names_the_chat_the_position_and_the_content() -> None:
    """Same chat, position and content give one key; any difference gives another."""
    key = turn_note_key("chat-1", 0, "hello")
    assert key == turn_note_key("chat-1", 0, "hello")
    assert key != turn_note_key("chat-2", 0, "hello")
    assert key != turn_note_key("chat-1", 2, "hello")
    assert key != turn_note_key("chat-1", 0, "hello!")


def test_put_then_get_returns_the_note() -> None:
    memo = TurnNoteMemo()
    memo.put(turn_note_key("c", 0, "hi"), "[Sotto: note]")
    assert memo.get(turn_note_key("c", 0, "hi")) == "[Sotto: note]"
    assert memo.get(turn_note_key("c", 0, "other")) is None


def test_inserting_past_the_cap_evicts_the_least_recently_used() -> None:
    """The memo never grows past its capacity, and a read keeps an entry fresh."""
    memo = TurnNoteMemo(capacity=3)
    keys = [turn_note_key("c", i, "m") for i in range(4)]
    for key in keys[:3]:
        memo.put(key, "n")
    assert memo.get(keys[0]) == "n"  # now the most recently used
    memo.put(keys[3], "n")
    assert len(memo) == 3
    assert memo.get(keys[1]) is None  # the least recently used went first
    assert memo.get(keys[0]) == "n"
    assert memo.get(keys[3]) == "n"


def test_a_capacity_below_one_is_refused() -> None:
    with pytest.raises(ValueError):
        TurnNoteMemo(capacity=0)


def test_concurrent_turns_do_not_corrupt_the_memo() -> None:
    """Many threads writing and reading at once leave a bounded, consistent memo."""
    memo = TurnNoteMemo(capacity=64)
    errors: list[BaseException] = []

    def worker(thread: int) -> None:
        try:
            for i in range(2000):
                key = turn_note_key(f"chat-{thread}", i % 100, "m")
                memo.put(key, f"{thread}:{i % 100}")
                value = memo.get(key)
                assert value is None or value == f"{thread}:{i % 100}"
        except BaseException as error:  # surfaced below
            errors.append(error)

    threads = [threading.Thread(target=worker, args=(n,)) for n in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert errors == []
    assert len(memo) == 64


def test_clear_empties_the_memo() -> None:
    memo = TurnNoteMemo()
    memo.put(turn_note_key("c", 0, "hi"), "n")
    memo.clear()
    assert len(memo) == 0


def test_earlier_message_keeps_its_memories_on_next_turn() -> None:
    """A recall hit rides the memoized note, so the message it was recalled for renders
    the same bytes on the next turn, whatever that turn recalls."""
    from datetime import datetime, timedelta, timezone

    from orchestrator.agent import PromptAssembler
    from orchestrator.model.types import ModelMessage, TurnContext

    now = datetime(2026, 8, 21, 14, 30, tzinfo=timezone(timedelta(hours=-7), "PDT"))
    assembler = PromptAssembler(turn_notes=TurnNoteMemo())
    first = [ModelMessage(role="user", content="what units do I like?")]
    turn1, _ = assembler.build(
        TurnContext(
            chat_id="chat-1",
            project_id=None,
            history=first,
            enabled_tools=[],
            disabled_tools=[],
            memories=["The user prefers metric units."],
            now=now,
        )
    )
    second = [
        *first,
        ModelMessage(role="assistant", content="Metric."),
        ModelMessage(role="user", content="when do I bake?"),
    ]
    turn2, _ = assembler.build(
        TurnContext(
            chat_id="chat-1",
            project_id=None,
            history=second,
            enabled_tools=[],
            disabled_tools=[],
            memories=["Bakes on Sundays."],
            now=now + timedelta(minutes=4),
        )
    )
    assert turn1[1].content.endswith("Related memories:\n- The user prefers metric units.]")
    assert turn2[1].content == turn1[1].content
    assert turn2[3].content.endswith("Related memories:\n- Bakes on Sundays.]")
    assert turn2[0].content == turn1[0].content


def test_clear_moves_the_memo_to_a_new_generation() -> None:
    """Each clear starts a new generation, so a turn can tell its recall went stale."""
    memo = TurnNoteMemo()
    before = memo.generation
    memo.clear()
    assert memo.generation == before + 1


def test_a_put_made_under_an_older_generation_is_refused() -> None:
    """A note built from recall that a clear overtook is never remembered."""
    memo = TurnNoteMemo()
    key = turn_note_key("chat-1", 0, "when?")
    stale = memo.generation
    memo.clear()

    memo.put(key, "[Sotto: Related memories:\n- A forgotten fact.]", generation=stale)
    assert memo.get(key) is None

    memo.put(key, "[Sotto: note]", generation=memo.generation)
    assert memo.get(key) == "[Sotto: note]"
