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
    BASE_SYSTEM_PROMPT,
    VOICE_SYSTEM_PROMPT,
    PromptAssembler,
    current_turn_now,
)
from orchestrator.model.types import ModelMessage, RagChunk, ToolSpec, TurnContext

_PARAMS: dict[str, object] = {"type": "object", "properties": {}}
_PDT = timezone(timedelta(hours=-7))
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


def test_empty_context_is_exactly_the_base_prompt() -> None:
    """With no tools, instructions, memory, or RAG the system text is the base."""
    assert _system_text(_ctx()) == BASE_SYSTEM_PROMPT


def test_text_turn_uses_the_markdown_persona() -> None:
    """A shown reply gets the text persona, which invites Markdown formatting."""
    assert "Markdown" in _system_text(_ctx(voice=False))


def test_voice_turn_uses_the_plain_spoken_persona() -> None:
    """A spoken reply swaps in the plain, brief persona (no Markdown), read aloud."""
    text = _system_text(_ctx(voice=True))
    assert text == VOICE_SYSTEM_PROMPT
    assert "read aloud" in text


def test_history_follows_the_system_message_in_order() -> None:
    """Block 6: the recent window trails the single system message, unchanged."""
    history = [
        ModelMessage(role="user", content="first"),
        ModelMessage(role="assistant", content="second"),
        ModelMessage(role="user", content="third"),
    ]
    messages, _tools = PromptAssembler().build(_ctx(history=history))
    assert messages[0].role == "system"
    assert [(m.role, m.content) for m in messages[1:]] == [
        ("user", "first"),
        ("assistant", "second"),
        ("user", "third"),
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
        "set_timer: Set a timer. (disabled; tell the user to enable it in the SOTTO app)" in on_hint
    )
    assert "Tool calling is off on this Mac" in off_hint
    assert "set_timer: Set a timer. (unavailable; tool calling is off on this Mac)" in off_hint
    assert "(disabled; tell the user to enable it" not in off_hint


def test_sections_render_in_inside_out_order() -> None:
    """Tools, then project instructions, then memory, then RAG (section 7)."""
    ctx = _ctx(
        enabled_tools=[ToolSpec("get_time", "Tell the time.", _PARAMS, "server")],
        disabled_tools=[ToolSpec("send_sms", "Send a text.", _PARAMS, "client", enabled=False)],
        project_instructions="Stay on topic.",
        memories=["The user prefers metric units."],
        rag_chunks=[RagChunk(text="Launch is on Friday.", source="notes.md")],
    )
    text = _system_text(ctx)
    order = [
        text.index("## Tools you can call"),
        text.index("## Tools that exist but are OFF"),
        text.index("## Project instructions"),
        text.index("## Memory"),
        text.index("## Retrieved context"),
    ]
    assert order == sorted(order)
    assert "The user prefers metric units." in text
    assert "Launch is on Friday." in text


def test_context_block_present_with_posture_and_lookup() -> None:
    """A turn carrying ``now`` gets the real-time-access posture and the
    lookup-over-guessing preference in the system message."""
    text = _system_text(_ctx(now=_NOW))
    assert "## Current context" in text
    assert "no live access" in text  # real-time posture
    assert "look" in text.lower() and "guessing" in text.lower()  # lookup preference


def test_the_clock_rides_the_latest_user_message_not_the_system_message() -> None:
    """The per-minute stamp sits on the latest user turn, so a changed minute does not
    invalidate the cached system prompt and history in front of it."""
    history = [
        ModelMessage(role="user", content="earlier"),
        ModelMessage(role="assistant", content="sure"),
        ModelMessage(role="user", content="what time is it?"),
    ]
    messages, _ = PromptAssembler().build(_ctx(now=_NOW, history=history))
    assert "14:30" not in messages[0].content
    assert messages[1].content == "earlier"
    assert messages[-1].content.startswith("[Current time: Friday, 2026-08-21, 14:30")
    assert messages[-1].content.endswith("what time is it?")
    assert history[-1].content == "what time is it?"  # the caller's history is not rewritten


def test_the_system_message_is_identical_across_minutes() -> None:
    """Prompt caching depends on this: two turns a minute apart share a system message."""
    one, _ = PromptAssembler().build(_ctx(now=_NOW))
    two, _ = PromptAssembler().build(_ctx(now=_NOW + timedelta(minutes=1)))
    assert one[0].content == two[0].content


def test_the_stamp_follows_the_user_message_through_a_tool_round() -> None:
    """Mid-turn the history ends in tool traffic; the stamp stays on the user message."""
    history = [
        ModelMessage(role="user", content="set a timer"),
        ModelMessage(role="assistant", content=None),
        ModelMessage(role="tool", content="ok", tool_call_id="1", name="set_timer"),
    ]
    messages, _ = PromptAssembler().build(_ctx(now=_NOW, history=history))
    assert messages[1].content.startswith("[Current time: ")
    assert messages[-1].content == "ok"


def test_context_block_absent_when_now_is_none() -> None:
    """With no ``now`` supplied, the current-context section and the stamp are omitted."""
    messages, _ = PromptAssembler().build(_ctx(now=None))
    assert "## Current context" not in messages[0].content
    assert messages[-1].content == "hi"


def test_current_turn_now_is_timezone_aware() -> None:
    """The live-turn clock helper returns a timezone-aware instant."""
    assert current_turn_now().tzinfo is not None


_NOTES = "When web_search is on, use it for live questions."


def _with_notes(tag: str = "m:1") -> PromptAssembler:
    """Build an assembler whose notes lookup knows only one tag."""
    return PromptAssembler(notes_for=lambda t: _NOTES if t == tag else None)


def test_notes_sit_between_persona_and_context() -> None:
    system = _with_notes().build(_ctx(now=_NOW), model="m:1")[0][0].content
    assert system.startswith(BASE_SYSTEM_PROMPT + "\n\n## Notes for this model\n" + _NOTES)
    assert system.index("## Notes for this model") < system.index("## Current context")


def test_voice_turn_gets_the_same_notes_after_the_voice_persona() -> None:
    system = _with_notes().build(_ctx(voice=True), model="m:1")[0][0].content
    assert system.startswith(VOICE_SYSTEM_PROMPT + "\n\n## Notes for this model\n" + _NOTES)


def test_no_file_or_no_model_is_exactly_todays_prompt() -> None:
    assert _with_notes().build(_ctx(), model="other:1")[0][0].content == BASE_SYSTEM_PROMPT
    assert _with_notes().build(_ctx())[0][0].content == BASE_SYSTEM_PROMPT


def test_system_message_identical_across_turns_with_notes() -> None:
    one, _ = _with_notes().build(_ctx(now=_NOW), model="m:1")
    two, _ = _with_notes().build(_ctx(now=_NOW + timedelta(minutes=7)), model="m:1")
    assert one[0].content == two[0].content
