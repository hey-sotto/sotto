# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Capture and summarization tests for the propose side of auto-capture (#63).

These cover ``docs/specs/memory.md`` section 7: the model proposes durable facts
from a finished turn, the proposals are never written silently, and every
proposal is a validated, scope-coupled candidate the confirmation round-trip can
POST back as ``source: assistant``. The model is the deterministic
``ScriptedModelClient`` so the suite stays GPU-free.
"""

from __future__ import annotations

import pytest

from orchestrator.memory import (
    MAX_CONTENT_CHARS,
    MemoryScope,
    MemorySource,
    validate_scope_coupling,
)
from orchestrator.memory_capture import (
    CAPTURE_ARTIFACT_OBJECT,
    CaptureConfig,
    MemoryProposal,
    build_capture_prompt,
    parse_proposals,
    proposals_to_artifact,
    propose_memories,
)
from orchestrator.model.testing import ScriptedModelClient
from orchestrator.model.types import ModelMessage

MODEL = "gemma4:quality-mlx"
PROJECT = "0b9d2c11-7a44-4f2a-bf0e-2d1c8a6b4e33"


def _history() -> list[ModelMessage]:
    """A small finished turn to summarize."""
    return [
        ModelMessage(role="user", content="I prefer metric units and 24-hour time."),
        ModelMessage(role="assistant", content="Noted, I will use metric and 24-hour time."),
    ]


def _client(text: str) -> ScriptedModelClient:
    """A scripted model that returns ``text`` as its whole completion."""
    from orchestrator.model.testing import ScriptedStep

    return ScriptedModelClient(steps=[ScriptedStep(text=text)])


# --- propose_memories: the master switch (spec section 5, memory.auto_capture) --


async def test_disabled_returns_nothing_and_never_calls_the_model() -> None:
    """With capture off, no proposal is made and the model is not consulted."""
    client = _client('[{"content": "x", "scope": "global"}]')
    proposals = await propose_memories(
        _history(),
        project_id=None,
        model_client=client,
        model=MODEL,
        config=CaptureConfig(enabled=False),
    )
    assert proposals == []
    assert client.calls == []


async def test_default_config_is_disabled() -> None:
    """Capture ships off by default (spec section 5, auto_capture default false)."""
    assert CaptureConfig().enabled is False


# --- propose_memories: the happy path ---------------------------------------


async def test_enabled_returns_assistant_sourced_proposals() -> None:
    """An enabled turn yields validated, assistant-sourced candidates."""
    client = _client('[{"content": "Prefers metric units and 24-hour time.", "scope": "global"}]')
    proposals = await propose_memories(
        _history(),
        project_id=None,
        model_client=client,
        model=MODEL,
        config=CaptureConfig(enabled=True),
    )
    assert len(proposals) == 1
    assert proposals[0].content == "Prefers metric units and 24-hour time."
    assert proposals[0].scope is MemoryScope.GLOBAL
    assert proposals[0].project_id is None
    assert proposals[0].source is MemorySource.ASSISTANT
    assert len(client.calls) == 1
    assert client.calls[0].model == MODEL


async def test_proposals_are_never_written_only_returned() -> None:
    """propose_memories returns candidates; it takes no store and writes nothing."""
    client = _client('[{"content": "A durable fact.", "scope": "global"}]')
    proposals = await propose_memories(
        _history(),
        project_id=None,
        model_client=client,
        model=MODEL,
        config=CaptureConfig(enabled=True),
    )
    # Every returned proposal is coupling-valid so the confirm round-trip's POST
    # cannot be rejected for a coupling reason it did not introduce.
    for proposal in proposals:
        validate_scope_coupling(proposal.scope, proposal.project_id)


# --- Scope mapping (spec section 2.1) ---------------------------------------


async def test_project_hint_maps_to_the_current_project() -> None:
    """A project-scoped hint in a project chat binds to that project's id."""
    client = _client('[{"content": "Deploy window is Tuesdays after 6pm.", "scope": "project"}]')
    proposals = await propose_memories(
        _history(),
        project_id=PROJECT,
        model_client=client,
        model=MODEL,
        config=CaptureConfig(enabled=True),
    )
    assert proposals[0].scope is MemoryScope.PROJECT
    assert proposals[0].project_id == PROJECT


async def test_project_hint_without_a_project_is_forced_global() -> None:
    """A no-project chat cannot mint a project memory, so it downgrades to global."""
    client = _client('[{"content": "Some fact.", "scope": "project"}]')
    proposals = await propose_memories(
        _history(),
        project_id=None,
        model_client=client,
        model=MODEL,
        config=CaptureConfig(enabled=True),
    )
    assert proposals[0].scope is MemoryScope.GLOBAL
    assert proposals[0].project_id is None


async def test_global_hint_in_a_project_chat_stays_global() -> None:
    """A general preference stays global even inside a project chat."""
    client = _client('[{"content": "Prefers concise answers.", "scope": "global"}]')
    proposals = await propose_memories(
        _history(),
        project_id=PROJECT,
        model_client=client,
        model=MODEL,
        config=CaptureConfig(enabled=True),
    )
    assert proposals[0].scope is MemoryScope.GLOBAL
    assert proposals[0].project_id is None


# --- Validation and hygiene of parsed proposals -----------------------------


def test_parse_skips_invalid_content() -> None:
    """Empty and over-long candidates are dropped, not raised on."""
    raw = (
        "["
        '{"content": "", "scope": "global"},'
        f'{{"content": "{"x" * (MAX_CONTENT_CHARS + 1)}", "scope": "global"}},'
        '{"content": "A keeper.", "scope": "global"}'
        "]"
    )
    proposals = parse_proposals(raw, project_id=None, max_proposals=6)
    assert [p.content for p in proposals] == ["A keeper."]


def test_parse_dedups_identical_content() -> None:
    """The same fact proposed twice yields one proposal, order preserved."""
    raw = (
        "["
        '{"content": "Likes tea.", "scope": "global"},'
        '{"content": "  Likes tea.  ", "scope": "global"},'
        '{"content": "Likes coffee too.", "scope": "global"}'
        "]"
    )
    proposals = parse_proposals(raw, project_id=None, max_proposals=6)
    assert [p.content for p in proposals] == ["Likes tea.", "Likes coffee too."]


def test_parse_caps_at_max_proposals() -> None:
    """No more than max_proposals candidates survive a chatty turn."""
    items = ",".join(f'{{"content": "Fact {i}.", "scope": "global"}}' for i in range(10))
    proposals = parse_proposals(f"[{items}]", project_id=None, max_proposals=3)
    assert len(proposals) == 3


def test_parse_strips_a_markdown_code_fence() -> None:
    """A model that wraps JSON in a ```json fence is still parsed."""
    raw = '```json\n[{"content": "Fenced fact.", "scope": "global"}]\n```'
    proposals = parse_proposals(raw, project_id=None, max_proposals=6)
    assert [p.content for p in proposals] == ["Fenced fact."]


def test_parse_extracts_an_array_amid_prose() -> None:
    """Leading prose before the array does not defeat parsing."""
    raw = 'Here is what I would remember:\n[{"content": "Amid prose.", "scope": "global"}]'
    proposals = parse_proposals(raw, project_id=None, max_proposals=6)
    assert [p.content for p in proposals] == ["Amid prose."]


def test_parse_malformed_json_yields_no_proposals() -> None:
    """Unparseable output degrades to no proposals rather than raising."""
    assert parse_proposals("not json at all", project_id=None, max_proposals=6) == []


def test_parse_empty_array_yields_no_proposals() -> None:
    """The model saying nothing is worth remembering yields no proposals."""
    assert parse_proposals("[]", project_id=None, max_proposals=6) == []


def test_parse_content_must_be_a_string() -> None:
    """A candidate whose content is not a string is dropped, not coerced."""
    raw = '[{"content": 42, "scope": "global"}, {"content": "Real.", "scope": "global"}]'
    proposals = parse_proposals(raw, project_id=None, max_proposals=6)
    assert [p.content for p in proposals] == ["Real."]


async def test_malformed_model_output_is_safe_in_the_loop() -> None:
    """propose_memories never raises into the turn on bad model output."""
    proposals = await propose_memories(
        _history(),
        project_id=None,
        model_client=_client("sorry, I cannot do that"),
        model=MODEL,
        config=CaptureConfig(enabled=True),
    )
    assert proposals == []


# --- The summarization prompt -----------------------------------------------


def test_prompt_carries_the_conversation_and_scope_choices() -> None:
    """The built prompt folds in the turn text and offers both scopes."""
    messages = build_capture_prompt(_history(), project_id=PROJECT)
    assert messages[0].role == "system"
    joined = "\n".join(m.content or "" for m in messages)
    assert "24-hour time" in joined
    assert "project" in joined.lower()
    assert "global" in joined.lower()


def test_prompt_for_a_no_project_chat_offers_global_only() -> None:
    """Without a project, the prompt does not offer a project scope."""
    messages = build_capture_prompt(_history(), project_id=None)
    joined = "\n".join(m.content or "" for m in messages)
    assert "global" in joined.lower()


async def test_default_max_proposals_is_applied() -> None:
    """The default cap bounds an over-eager model when config omits max."""
    items = ",".join(f'{{"content": "Fact {i}.", "scope": "global"}}' for i in range(10))
    proposals = await propose_memories(
        _history(),
        project_id=None,
        model_client=_client(f"[{items}]"),
        model=MODEL,
        config=CaptureConfig(enabled=True),
    )
    assert len(proposals) == CaptureConfig().max_proposals


def test_proposal_defaults_to_assistant_source() -> None:
    """A bare proposal is assistant-sourced, matching the confirm POST."""
    proposal = MemoryProposal(content="x", scope=MemoryScope.GLOBAL)
    assert proposal.source is MemorySource.ASSISTANT


@pytest.mark.parametrize("bad", ["{}", '{"content": "x"}', "null", "123"])
def test_parse_non_array_shapes_are_tolerated(bad: str) -> None:
    """Object, scalar, and null top-level shapes never raise."""
    assert parse_proposals(bad, project_id=None, max_proposals=6) == []


def test_parse_pathologically_nested_json_degrades_not_raises() -> None:
    """Deeply nested output trips json's recursion limit, but must not raise."""
    depth = 200_000
    raw = "[" * depth + "]" * depth
    assert parse_proposals(raw, project_id=None, max_proposals=6) == []


def test_parse_non_positive_cap_yields_no_proposals() -> None:
    """A zero or negative cap means capture nothing, not one straggler."""
    raw = '[{"content": "A fact.", "scope": "global"}]'
    assert parse_proposals(raw, project_id=None, max_proposals=0) == []
    assert parse_proposals(raw, project_id=None, max_proposals=-5) == []


def test_parse_object_wrapper_prefers_the_content_array() -> None:
    """An object wrapping a reasoning array and a memories array picks the latter."""
    raw = (
        '{"reasoning": ["thinking out loud"], '
        '"memories": [{"content": "The real fact.", "scope": "global"}]}'
    )
    proposals = parse_proposals(raw, project_id=None, max_proposals=6)
    assert [p.content for p in proposals] == ["The real fact."]


# --- proposals_to_artifact: the out-of-band turn artifact (spec section 7) ----


def test_artifact_frames_the_confirm_round_trip_fields() -> None:
    """The artifact renders exactly the fields the confirm POST /v1/memories needs."""
    proposals = [
        MemoryProposal(
            content="Prefers metric units and 24-hour time.",
            scope=MemoryScope.GLOBAL,
            rationale="stated a standing preference",
        ),
        MemoryProposal(
            content="Deploy window is Tuesdays after 6pm.",
            scope=MemoryScope.PROJECT,
            project_id=PROJECT,
        ),
    ]
    artifact = proposals_to_artifact(proposals)
    assert artifact["object"] == CAPTURE_ARTIFACT_OBJECT
    assert artifact["data"] == [
        {
            "content": "Prefers metric units and 24-hour time.",
            "scope": "global",
            "project_id": None,
            "source": "assistant",
            "rationale": "stated a standing preference",
        },
        {
            "content": "Deploy window is Tuesdays after 6pm.",
            "scope": "project",
            "project_id": PROJECT,
            "source": "assistant",
            "rationale": "",
        },
    ]


def test_artifact_is_json_serializable_with_no_leaked_embedding() -> None:
    """The artifact is plain JSON and carries no embedding or vector field."""
    import json

    artifact = proposals_to_artifact(
        [MemoryProposal(content="A durable fact.", scope=MemoryScope.GLOBAL)]
    )
    encoded = json.loads(json.dumps(artifact))
    assert encoded == artifact
    assert "embedding" not in encoded["data"][0]


def test_artifact_of_no_proposals_has_an_empty_data_list() -> None:
    """No proposals still frames a well-formed artifact rather than a bare null."""
    artifact = proposals_to_artifact([])
    assert artifact == {"object": CAPTURE_ARTIFACT_OBJECT, "data": []}
