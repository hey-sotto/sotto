# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Tests for inside-out prompt assembly (docs/specs/agent-loop.md section 7).

These exercise PromptAssembler.build directly, asserting the labeled-section
ordering, the two-tier tool exposure invariant, and that project instructions
appear only when the turn belongs to a project that carries them.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from orchestrator.agent import (
    SYSTEM_PROMPT,
    PromptAssembler,
    current_turn_now,
)
from orchestrator.model.types import ModelMessage, RagChunk, ToolSpec, TurnContext
from orchestrator.turn_notes import TurnNoteMemo

_PARAMS: dict[str, object] = {"type": "object", "properties": {}}
_PDT = timezone(timedelta(hours=-7), "PDT")
_NOW = datetime(2026, 8, 21, 14, 30, tzinfo=_PDT)


def _ctx(**overrides: object) -> TurnContext:
    """Build a minimal TurnContext, overriding named fields."""
    base: dict[str, object] = {
        "chat_id": "chat-1",
        "project_id": None,
        "history": [ModelMessage(role="user", content="hi")],
        "enabled_tools": [],
        "disabled_tools": [],
    }
    base.update(overrides)
    return TurnContext(**base)  # type: ignore[arg-type]


def _system_text(ctx: TurnContext) -> str:
    """Return the single leading system message text the assembler produced."""
    messages, _tools = PromptAssembler().build(ctx)
    assert messages[0].role == "system"
    return messages[0].content or ""


def test_empty_context_is_exactly_the_shared_persona() -> None:
    """With no tools, instructions, memory, or RAG the system text is the persona."""
    assert _system_text(_ctx()) == SYSTEM_PROMPT


def test_voice_and_text_turns_share_one_system_message() -> None:
    """The cache depends on it: one system message serves both delivery modes."""
    tools = {
        "enabled_tools": [ToolSpec("get_time", "Tell the time.", _PARAMS, "server")],
        "disabled_tools": [ToolSpec("send_sms", "Send a text.", _PARAMS, "client", enabled=False)],
        "project_instructions": "Stay on topic.",
        "now": _NOW,
    }
    voice, _ = PromptAssembler().build(_ctx(voice=True, **tools))
    text, _ = PromptAssembler().build(_ctx(voice=False, **tools))
    assert voice[0].content == text[0].content


def test_the_persona_is_the_shown_persona_and_leaves_spoken_rules_to_the_note() -> None:
    """The shared persona keeps the identity, the Markdown guidance, honesty and the
    OFF-tool rule, and says nothing about spoken replies: any "when spoken" rule in it
    made the model stop calling tools (agent-loop.md 7.1). The spoken rules ride the
    note instead."""
    assert "You are Sotto" in SYSTEM_PROMPT
    assert "SOTTO" not in SYSTEM_PROMPT
    assert "\n" not in SYSTEM_PROMPT  # one paragraph
    assert "Format replies in Markdown when it helps the reader" in SYSTEM_PROMPT
    assert "OFF tool" in SYSTEM_PROMPT
    assert "say so instead of guessing" in SYSTEM_PROMPT
    for spoken_rule in ("read aloud", "no markdown", "sentence or two", "If the reply will be"):
        assert spoken_rule not in SYSTEM_PROMPT


def test_the_persona_reads_the_note() -> None:
    """Each note carries its own message's time, the latest one decides delivery, and the
    note is never quoted."""
    assert "ends with a bracketed note added by the Sotto app" in SYSTEM_PROMPT
    assert "the time the message was sent" in SYSTEM_PROMPT
    assert SYSTEM_PROMPT.endswith("Follow the note on the latest message, and never quote it.")


def test_the_spoken_note_carries_the_spoken_rules() -> None:
    voice, _ = PromptAssembler().build(_ctx(voice=True, now=_NOW))
    assert voice[-1].content.endswith(
        "Reply will be spoken: plain conversational speech with no markdown, code fences, "
        "bullets, or tables, a sentence or two unless asked for more.]"
    )


def test_a_voice_turn_note_says_spoken_and_a_text_turn_note_says_shown() -> None:
    """The per-turn delivery note on the user message carries the mode."""
    voice, _ = PromptAssembler().build(_ctx(voice=True, now=_NOW))
    text, _ = PromptAssembler().build(_ctx(voice=False, now=_NOW))
    assert voice[-1].content == (
        "hi\n\n[Sotto: Friday, 2026-08-21, 14:30 PDT. "
        "Reply will be spoken: plain conversational speech with no markdown, code fences, "
        "bullets, or tables, a sentence or two unless asked for more.]"
    )
    assert text[-1].content == (
        "hi\n\n[Sotto: Friday, 2026-08-21, 14:30 PDT. Reply will be shown on screen.]"
    )


def test_rag_renders_in_the_system_message_and_memories_do_not() -> None:
    """RAG chunks reach the system message; recalled memories ride the turn note."""
    text = _system_text(
        _ctx(
            memories=["The user prefers metric units."],
            rag_chunks=[RagChunk(text="Launch is on Friday.", source="notes.md")],
        )
    )
    assert "The user prefers metric units." not in text
    assert "Launch is on Friday." in text


def test_recall_hits_ride_the_latest_turn_note() -> None:
    """The system message has no ``## Memory`` section, and the latest user message
    ends with the turn's recall hits inside its note (agent-loop.md 7.1)."""
    history = [
        _user("what units do I like?"),
        ModelMessage(role="assistant", content="Metric."),
        _user("and for the recipe?"),
    ]
    memories = ["The user prefers metric units.", "Bakes on Sundays."]
    messages, _ = PromptAssembler().build(_ctx(now=_NOW, history=history, memories=memories))
    assert "## Memory" not in messages[0].content
    assert "metric units" not in messages[0].content
    assert messages[-1].content == (
        "and for the recipe?\n\n[Sotto: Friday, 2026-08-21, 14:30 PDT. "
        "Reply will be shown on screen.\n"
        "Related memories:\n"
        "- The user prefers metric units.\n"
        "- Bakes on Sundays.]"
    )
    # The hits were recalled for the latest message, so an earlier one does not repeat them.
    assert messages[1].content == "what units do I like?" + _TEXT_NOTE


def test_recall_hits_keep_the_system_message_identical() -> None:
    """A turn with hits and one without share one system message (the prompt cache)."""
    with_hits, _ = PromptAssembler().build(_ctx(now=_NOW, memories=["Bakes on Sundays."]))
    without, _ = PromptAssembler().build(_ctx(now=_NOW))
    assert with_hits[0].content == without[0].content


def test_a_recall_hit_is_kept_on_one_line() -> None:
    """A memory's own line breaks are folded, so it cannot open a line in the note."""
    messages, _ = PromptAssembler().build(_ctx(memories=["Likes\n## tea   and\ncake"]))
    assert messages[-1].content.endswith("Related memories:\n- Likes ## tea and cake]")


def test_a_bracket_in_a_recall_hit_cannot_close_the_note() -> None:
    """A ``]`` in a memory becomes ``)``, so the note's own bracket is its only close."""
    messages, _ = PromptAssembler().build(_ctx(memories=["Wi-Fi is [guest] then] ok"]))
    note = messages[-1].content.split("\n\n", 1)[1]
    assert note.endswith("Related memories:\n- Wi-Fi is [guest) then) ok]")
    assert note.count("]") == 1


def test_notes_block_follows_project_instructions() -> None:
    """The project notes block sits right after the project instructions."""
    notes = "## Project notes\n- The tomatoes go in the north bed."
    ctx = _ctx(
        project_instructions="Plan the beds.",
        project_notes=notes,
        rag_chunks=[RagChunk(text="Launch is on Friday.", source="notes.md")],
    )
    text = _system_text(ctx)
    assert "## Project instructions\nPlan the beds.\n\n" + notes + "\n\n## Retrieved" in text


def test_no_project_notes_adds_nothing() -> None:
    """A turn with no notes block is exactly the prompt it was without the feature."""
    assert _system_text(_ctx(project_notes=None)) == SYSTEM_PROMPT


def test_history_follows_the_system_message_in_order() -> None:
    """Block 6: the recent window trails the single system message in order, each user
    message followed only by its note."""
    history = [
        ModelMessage(role="user", content="first"),
        ModelMessage(role="assistant", content="second"),
        ModelMessage(role="user", content="third"),
    ]
    messages, _tools = PromptAssembler().build(_ctx(history=history))
    note = "\n\n[Sotto: Reply will be shown on screen.]"
    assert messages[0].role == "system"
    assert [(m.role, m.content) for m in messages[1:]] == [
        ("user", "first" + note),
        ("assistant", "second"),
        ("user", "third" + note),
    ]


def test_project_instructions_render_under_their_header() -> None:
    """A set project_instructions appears under a ## Project instructions header."""
    text = _system_text(_ctx(project_instructions="Be concise. Default to checklists."))
    assert "## Project instructions" in text
    _before, _, after = text.partition("## Project instructions")
    assert after.lstrip().startswith("Be concise. Default to checklists.")


def test_no_project_instructions_omits_the_header() -> None:
    """When project_instructions is None the header is absent entirely."""
    assert "## Project instructions" not in _system_text(_ctx(project_instructions=None))


def test_disabled_tools_are_a_visible_only_catalog() -> None:
    """Disabled tools list name and description under the OFF header, sorted."""
    disabled = [
        ToolSpec("send_sms", "Send a text message.", _PARAMS, "client", "high", enabled=False),
        ToolSpec("place_call", "Start a phone call.", _PARAMS, "client", "high", enabled=False),
    ]
    text = _system_text(_ctx(disabled_tools=disabled))
    assert "## Tools that exist but are OFF" in text
    assert "send_sms: Send a text message." in text
    assert "place_call: Start a phone call." in text
    # Deterministic ordering: sorted by name, so place_call precedes send_sms.
    assert text.index("place_call") < text.index("send_sms")


def test_build_returns_only_enabled_tools_disjoint_from_disabled() -> None:
    """The returned tools equal enabled_tools and are disjoint from disabled."""
    enabled = [ToolSpec("get_time", "Tell the time.", _PARAMS, "server")]
    disabled = [ToolSpec("send_sms", "Send a text message.", _PARAMS, "client", enabled=False)]
    _messages, tools = PromptAssembler().build(_ctx(enabled_tools=enabled, disabled_tools=disabled))
    names = {t.name for t in tools}
    assert names == {"get_time"}
    assert names.isdisjoint({t.name for t in disabled})


def test_catalog_tools_say_calling_is_off_when_dispatch_is_off() -> None:
    """With no dispatcher the hint is not 'enable it in the app', which may already be done."""
    disabled = [ToolSpec("set_timer", "Set a timer.", _PARAMS, "client", enabled=False)]
    on_hint = _system_text(_ctx(disabled_tools=disabled))
    off_hint = _system_text(_ctx(disabled_tools=disabled, dispatch_enabled=False))

    assert (
        "set_timer: Set a timer. (disabled; tell the user to enable it in the Sotto app)" in on_hint
    )
    assert "Tool calling is off on this Mac" in off_hint
    assert "set_timer: Set a timer. (unavailable; tool calling is off on this Mac)" in off_hint
    assert "(disabled; tell the user to enable it" not in off_hint


def test_sections_render_in_inside_out_order() -> None:
    """Tools, then project instructions, then project notes, then RAG (section 7)."""
    ctx = _ctx(
        enabled_tools=[ToolSpec("get_time", "Tell the time.", _PARAMS, "server")],
        disabled_tools=[ToolSpec("send_sms", "Send a text.", _PARAMS, "client", enabled=False)],
        project_instructions="Stay on topic.",
        project_notes="## Project notes\n- Launch moved to Monday.",
        memories=["The user prefers metric units."],
        rag_chunks=[RagChunk(text="Launch is on Friday.", source="notes.md")],
    )
    text = _system_text(ctx)
    order = [
        text.index("## Tools you can call"),
        text.index("## Tools that exist but are OFF"),
        text.index("## Project instructions"),
        text.index("## Project notes"),
        text.index("## Retrieved context"),
    ]
    assert order == sorted(order)
    assert "## Memory" not in text
    assert "Launch is on Friday." in text


def test_context_block_present_with_posture_and_lookup() -> None:
    """A turn carrying ``now`` gets the real-time-access posture and the
    lookup-over-guessing preference in the system message."""
    text = _system_text(_ctx(now=_NOW))
    assert "## Current context" in text
    assert "no live access" in text  # real-time posture
    assert "look" in text.lower() and "guessing" in text.lower()  # lookup preference


_TEXT_NOTE = "\n\n[Sotto: Friday, 2026-08-21, 14:30 PDT. Reply will be shown on screen.]"


def test_the_note_ends_the_latest_user_message_not_the_system_message() -> None:
    """The per-turn note sits at the end of the latest user turn, after its content, so a
    changed minute departs from the cached prompt only after the user's own words."""
    history = [ModelMessage(role="user", content="what time is it?")]
    messages, _ = PromptAssembler().build(_ctx(now=_NOW, history=history))
    assert "14:30" not in messages[0].content
    assert messages[-1].content == "what time is it?" + _TEXT_NOTE
    assert history[-1].content == "what time is it?"  # the caller's history is not rewritten


def test_the_system_message_is_identical_across_minutes() -> None:
    """Prompt caching depends on this: two turns a minute apart share a system message."""
    one, _ = PromptAssembler().build(_ctx(now=_NOW))
    two, _ = PromptAssembler().build(_ctx(now=_NOW + timedelta(minutes=1)))
    assert one[0].content == two[0].content


def test_the_note_follows_the_user_message_through_a_tool_round() -> None:
    """Mid-turn the history ends in tool traffic; the note stays on the user message."""
    history = [
        ModelMessage(role="user", content="set a timer"),
        ModelMessage(role="assistant", content=None),
        ModelMessage(role="tool", content="ok", tool_call_id="1", name="set_timer"),
    ]
    messages, _ = PromptAssembler().build(_ctx(now=_NOW, history=history))
    assert messages[1].content == "set a timer" + _TEXT_NOTE
    assert messages[-1].content == "ok"


def test_with_no_now_the_note_carries_only_the_delivery_mode() -> None:
    """With no ``now`` supplied, the current-context section is omitted and the note
    still says how the reply is delivered."""
    voice, _ = PromptAssembler().build(_ctx(now=None, voice=True))
    text, _ = PromptAssembler().build(_ctx(now=None))
    assert "## Current context" not in text[0].content
    assert voice[0].content == text[0].content
    assert voice[-1].content == (
        "hi\n\n[Sotto: Reply will be spoken: plain conversational speech with no markdown, "
        "code fences, bullets, or tables, a sentence or two unless asked for more.]"
    )
    assert text[-1].content == "hi\n\n[Sotto: Reply will be shown on screen.]"


def test_a_missed_earlier_message_keeps_the_note_it_was_given() -> None:
    """After a restart (an empty memo) an earlier message misses once; the note it gets
    then is remembered, so the next turn renders it the same."""
    memo = TurnNoteMemo()
    assembler = PromptAssembler(turn_notes=memo)
    history = [
        _user("first"),
        ModelMessage(role="assistant", content="One."),
        _user("second"),
        ModelMessage(role="assistant", content="Two."),
        _user("third"),
    ]
    assembler.build(_ctx(now=_NOW - timedelta(hours=1), history=history[:3]))
    memo.clear()  # the process restarted
    turn1, _ = assembler.build(_ctx(now=_NOW, history=history))
    later = [*history, ModelMessage(role="assistant", content="Three."), _user("fourth")]
    turn2, _ = assembler.build(_ctx(now=_NOW + timedelta(minutes=7), history=later))
    assert turn2[1].content == turn1[1].content
    assert turn2[3].content == turn1[3].content
    assert turn2[5].content == turn1[5].content
    assert turn2[-1].content.endswith("14:37 PDT. Reply will be shown on screen.]")


def test_with_no_user_message_the_note_goes_last_in_the_system_message() -> None:
    """Nothing can carry the note, so it ends the system message instead."""
    messages, _ = PromptAssembler().build(_ctx(now=_NOW, history=[]))
    assert messages[0].content.endswith(_TEXT_NOTE)


def test_a_follow_up_renders_the_earlier_user_message_byte_identically() -> None:
    """Turn 2 re-renders user message 1 exactly as turn 1 sent it, though the clock moved,
    so the cached prefix runs through it; user message 2 carries the new time."""
    assembler = PromptAssembler(turn_notes=TurnNoteMemo())
    first = [ModelMessage(role="user", content="what's on today?")]
    turn1, _ = assembler.build(_ctx(now=_NOW, history=first))
    later = _NOW + timedelta(hours=1, minutes=5)
    second = [
        *first,
        ModelMessage(role="assistant", content="Nothing."),
        ModelMessage(role="user", content="and tomorrow?"),
    ]
    turn2, _ = assembler.build(_ctx(now=later, history=second, voice=True))
    assert turn2[1].content == turn1[1].content
    assert turn2[2].content == "Nothing."
    assert turn2[3].content == (
        "and tomorrow?\n\n[Sotto: Friday, 2026-08-21, 15:35 PDT. "
        "Reply will be spoken: plain conversational speech with no markdown, code fences, "
        "bullets, or tables, a sentence or two unless asked for more.]"
    )


def test_the_latest_user_message_is_never_read_from_the_memo() -> None:
    """A resent latest message (a retry) gets the current time, not the remembered one."""
    assembler = PromptAssembler(turn_notes=TurnNoteMemo())
    assembler.build(_ctx(now=_NOW))
    retry, _ = assembler.build(_ctx(now=_NOW + timedelta(minutes=3)))
    assert retry[-1].content.endswith("14:33 PDT. Reply will be shown on screen.]")


def test_another_chat_with_the_same_opening_does_not_share_its_note() -> None:
    """The memo is keyed on the chat id, so a new chat never inherits an old time."""
    assembler = PromptAssembler(turn_notes=TurnNoteMemo())
    opening = ModelMessage(role="user", content="set a timer for 2 minutes")
    assembler.build(_ctx(chat_id="chat-a", now=_NOW, history=[opening]))
    later = _NOW + timedelta(days=1)
    history = [opening, ModelMessage(role="assistant", content="Done."), _user("thanks")]
    messages, _ = assembler.build(_ctx(chat_id="chat-b", now=later, history=history))
    assert messages[1].content.endswith("2026-08-22, 14:30 PDT. Reply will be shown on screen.]")


def test_a_chatless_turn_uses_no_memo() -> None:
    """With no chat id (``store: false``) every user message gets this turn's note."""
    memo = TurnNoteMemo()
    assembler = PromptAssembler(turn_notes=memo)
    opening = ModelMessage(role="user", content="hello")
    assembler.build(_ctx(chat_id=None, now=_NOW, history=[opening]))
    assert len(memo) == 0
    later = _NOW + timedelta(minutes=10)
    history = [opening, ModelMessage(role="assistant", content="Hi."), _user("again")]
    messages, _ = assembler.build(_ctx(chat_id=None, now=later, history=history))
    assert messages[1].content.endswith("14:40 PDT. Reply will be shown on screen.]")


def test_an_assembler_without_a_memo_gives_every_message_this_turns_note() -> None:
    """The eval's assemblers carry no memo, so a seeded history renders deterministically."""
    assembler = PromptAssembler()
    assembler.build(_ctx(now=_NOW - timedelta(hours=2)))
    history = [_user("hi"), ModelMessage(role="assistant", content="Hey."), _user("next")]
    messages, _ = assembler.build(_ctx(now=_NOW, history=history))
    assert messages[1].content == "hi" + _TEXT_NOTE
    assert messages[3].content == "next" + _TEXT_NOTE


def _user(content: str) -> ModelMessage:
    """A user message with ``content``."""
    return ModelMessage(role="user", content=content)


def test_current_turn_now_is_timezone_aware() -> None:
    """The live-turn clock helper returns a timezone-aware instant."""
    assert current_turn_now().tzinfo is not None


_NOTES = "When web_search is on, use it for live questions."


def _with_notes(tag: str = "m:1") -> PromptAssembler:
    """Build an assembler whose notes lookup knows only one tag."""
    return PromptAssembler(notes_for=lambda t: _NOTES if t == tag else None)


def test_notes_sit_between_persona_and_context() -> None:
    system = _with_notes().build(_ctx(now=_NOW), model="m:1")[0][0].content
    assert system.startswith(SYSTEM_PROMPT + "\n\n## Notes for this model\n" + _NOTES)
    assert system.index("## Notes for this model") < system.index("## Current context")


def test_voice_turn_gets_the_same_notes_after_the_shared_persona() -> None:
    system = _with_notes().build(_ctx(voice=True), model="m:1")[0][0].content
    assert system.startswith(SYSTEM_PROMPT + "\n\n## Notes for this model\n" + _NOTES)


def test_no_file_or_no_model_is_exactly_todays_prompt() -> None:
    assert _with_notes().build(_ctx(), model="other:1")[0][0].content == SYSTEM_PROMPT
    assert _with_notes().build(_ctx())[0][0].content == SYSTEM_PROMPT


def test_system_message_identical_across_turns_with_notes() -> None:
    one, _ = _with_notes().build(_ctx(now=_NOW), model="m:1")
    two, _ = _with_notes().build(_ctx(now=_NOW + timedelta(minutes=7)), model="m:1")
    assert one[0].content == two[0].content


def test_a_turn_whose_recall_a_memo_clear_overtook_remembers_nothing() -> None:
    """A memory forgotten between recall and assembly never settles into the memo."""
    memo = TurnNoteMemo()
    assembler = PromptAssembler(turn_notes=memo)
    generation = memo.generation
    memo.clear()  # a memory delete landed after this turn recalled its memories

    assembler.build(_ctx(now=_NOW, memories=["A forgotten fact."], memo_generation=generation))

    assert len(memo) == 0
