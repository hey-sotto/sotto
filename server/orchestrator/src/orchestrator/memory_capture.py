# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Capture and summarization of salient conversation context (spec section 7).

This module is the *propose* side of the global-memory auto-capture flow. When
``memory.auto_capture`` is on (spec section 5), a finished turn is summarized by
the model into a small set of durable, cross-chat facts worth remembering. The
result is a list of :class:`MemoryProposal` candidates and nothing more: capture
never writes to the store. The design is deliberate (spec section 7): "propose
then confirm, never silent write". A proposal travels back to the client as a
turn artifact, and only on the user's confirmation does the client issue the
documented ``POST /v1/memories`` with ``source: assistant``. Wiring that artifact
into the SSE turn stream and the confirm round-trip is downstream of this slice;
what lands here is the model-facing capture step, GPU-free and fully testable
behind the :class:`~orchestrator.model.types.ModelClient` boundary.

Every proposal is validated the same way a stored memory is: content bounds and
scope/project coupling (:mod:`orchestrator.memory`), so a confirmation POST can
never be rejected for a coupling reason capture introduced. Malformed model
output degrades to zero proposals rather than raising into the turn, because a
best-effort memory suggestion must never break the reply the user actually asked
for.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Iterable
from dataclasses import dataclass, replace
from typing import Any

from orchestrator.memory import (
    MemoryScope,
    MemorySource,
    MemoryValidationError,
    validate_content,
    validate_scope_coupling,
)
from orchestrator.memory_policy import MemoryOverrides
from orchestrator.model.types import (
    Completed,
    ModelClient,
    ModelMessage,
    ModelRequest,
    TextDelta,
)
from orchestrator.store import ProjectId

logger = logging.getLogger(__name__)

# Default ceiling on proposals per turn. Capture is a suggestion, not a firehose:
# a chatty turn should surface a handful of the most salient facts for the user
# to confirm, not dozens. Overridable via CaptureConfig; not a spec config key.
DEFAULT_MAX_PROPOSALS = 3

# A low temperature keeps extraction faithful to the turn rather than inventive.
_CAPTURE_TEMPERATURE = 0.2

# The wire ``object`` type for the capture turn artifact (spec section 7). The
# proposals ride the completion's SSE stream out of band of the OpenAI chunk
# shape: a stock client ignores any data event that is not a
# ``chat.completion.chunk`` (api.md section 8.4), while the SOTTO phone reads this
# one, shows the proposals for confirmation, and POSTs the confirmed ones back to
# ``/v1/memories`` with ``source: assistant``. Nothing is stored without that
# round trip.
CAPTURE_ARTIFACT_OBJECT = "sotto.memory.proposals"


@dataclass(frozen=True, slots=True)
class CaptureConfig:
    """Tunables for the capture step (spec section 5, ``memory.auto_capture``).

    Arguments:
        enabled: The master switch. Ships off by default; a chat opts in. When
            false, :func:`propose_memories` returns nothing and never calls the
            model.
        max_proposals: Ceiling on proposals returned per turn.
    """

    enabled: bool = False
    max_proposals: int = DEFAULT_MAX_PROPOSALS


def resolve_capture_config(base: CaptureConfig, overrides: MemoryOverrides) -> CaptureConfig:
    """Overlay a project's ``auto_capture`` override onto the capture config.

    The one per-project capture knob (spec section 5) is ``auto_capture``, which
    maps to the capture master switch. When the project does not override it the
    base config is returned unchanged. Lives here rather than in
    :mod:`orchestrator.memory_policy` so the override model stays free of the model
    layer this module depends on.

    Arguments:
        base: The deployment-wide capture config.
        overrides: The owning project's overrides.

    Returns:
        The effective capture config for a turn in that project.
    """
    if overrides.auto_capture is None:
        return base
    return replace(base, enabled=overrides.auto_capture)


@dataclass(slots=True)
class MemoryProposal:
    """A candidate memory awaiting the user's confirmation (spec section 7).

    A proposal carries exactly the fields the confirmation round-trip needs to
    issue ``POST /v1/memories``. It is never persisted by capture; the store is
    written only after the user confirms. ``source`` defaults to ``assistant``
    because the model proposed it, matching the documented confirm POST.

    Arguments:
        content: The proposed memory, plain prose within the store's bounds.
        scope: The retrieval boundary, global or project.
        project_id: Owning project when scope is project, else None. Coupled to
            scope exactly as a stored memory is.
        source: How the candidate arose; assistant for a model proposal.
        rationale: An optional one-line reason, advisory context for the
            confirmation surface only. Never embedded and never stored.
    """

    content: str
    scope: MemoryScope
    project_id: ProjectId | None = None
    source: MemorySource = MemorySource.ASSISTANT
    rationale: str = ""


def proposals_to_artifact(proposals: list[MemoryProposal]) -> dict[str, Any]:
    """Frame captured proposals as the out-of-band turn artifact (spec section 7).

    The result is plain JSON carrying exactly the fields the confirmation
    round-trip's ``POST /v1/memories`` needs (``content``, ``scope``,
    ``project_id``, ``source``) plus the advisory ``rationale`` the confirmation
    surface renders. It is tagged with :data:`CAPTURE_ARTIFACT_OBJECT` so a stock
    OpenAI client ignores it on the shared SSE stream (api.md section 8.4) while the
    phone recognizes and confirms it. No embedding or vector ever appears: the
    server embeds only on the confirmed write.

    Arguments:
        proposals: The validated candidates to deliver. May be empty.

    Returns:
        The artifact object: an ``object`` tag and a ``data`` list of proposal
        dicts, in the order the candidates were proposed.
    """
    return {
        "object": CAPTURE_ARTIFACT_OBJECT,
        "data": [_proposal_to_wire(proposal) for proposal in proposals],
    }


def _proposal_to_wire(proposal: MemoryProposal) -> dict[str, Any]:
    """Render one proposal as the JSON the confirm round-trip POSTs back."""
    return {
        "content": proposal.content,
        "scope": proposal.scope.value,
        "project_id": proposal.project_id,
        "source": proposal.source.value,
        "rationale": proposal.rationale,
    }


def build_capture_prompt(
    history: list[ModelMessage], *, project_id: ProjectId | None
) -> list[ModelMessage]:
    """Build the summarization request for a finished turn (spec section 7).

    The system message instructs the model to act as a memory extractor and emit
    a strict JSON array of durable facts. Scope guidance depends on context: a
    project chat may propose either scope, while a no-project chat can only mint
    global memories (spec section 2.1), so the prompt does not offer a project
    scope it could not honor.

    Arguments:
        history: The finished turn's messages, in chronological order.
        project_id: The chat's project, or None for a no-project chat.

    Returns:
        A two-message request: the extractor system prompt and the rendered
        transcript to summarize.
    """
    if project_id is None:
        scope_rule = (
            'Use "global" for the scope of every fact. This conversation has no '
            "project, so only global facts can be remembered."
        )
    else:
        scope_rule = (
            'Set "scope" to "project" for a fact that is specific to the work of '
            'this project, or "global" for a general fact or preference about the '
            "user that would apply in any conversation."
        )

    system = ModelMessage(
        role="system",
        content=(
            "You extract durable memories from a finished conversation. Return "
            "ONLY a JSON array. Each element is an object with a plain-prose "
            '"content" string and a "scope" string. Capture only durable facts, '
            "stable preferences, and standing instructions that would help in a "
            "later, unrelated conversation. Do not capture ephemeral, one-off, or "
            "time-bound details, questions, or anything already obvious. Keep each "
            "content to a single concise sentence with no markdown. " + scope_rule + " "
            "If nothing is worth remembering, return an empty array []."
        ),
    )
    user = ModelMessage(
        role="user",
        content="Conversation to summarize into memories:\n\n" + _render_transcript(history),
    )
    return [system, user]


async def propose_memories(
    history: list[ModelMessage],
    *,
    project_id: ProjectId | None,
    model_client: ModelClient,
    model: str,
    config: CaptureConfig | None = None,
) -> list[MemoryProposal]:
    """Summarize a finished turn into memory proposals (spec section 7).

    When capture is disabled the model is never consulted and the result is
    empty. Otherwise the turn is summarized by a single non-tool completion, and
    the model's JSON is parsed into validated, scope-coupled proposals. Nothing
    is written: the caller surfaces the proposals for confirmation. Any failure
    to reach or parse the model degrades to zero proposals; capture must never
    break the turn.

    Arguments:
        history: The finished turn's messages, in chronological order.
        project_id: The chat's project, or None for a no-project chat.
        model_client: The model boundary to run the summarization completion on.
        model: The resolved backend tag the caller's router chose.
        config: Capture tunables, or None for the disabled-by-default baseline.

    Returns:
        The proposed candidates, capped and deduplicated, possibly empty.
    """
    config = config or CaptureConfig()
    if not config.enabled:
        return []

    request = ModelRequest(
        model=model,
        messages=build_capture_prompt(history, project_id=project_id),
        temperature=_CAPTURE_TEMPERATURE,
    )
    try:
        raw = await _collect_text(model_client, request)
    except Exception:  # a best-effort suggestion never breaks the turn
        logger.warning("memory capture: model call failed, proposing nothing", exc_info=True)
        return []

    return parse_proposals(raw, project_id=project_id, max_proposals=config.max_proposals)


def parse_proposals(
    raw: str, *, project_id: ProjectId | None, max_proposals: int
) -> list[MemoryProposal]:
    """Parse model output into validated proposals (spec sections 1.1, 2.1).

    The model is asked for a bare JSON array, but real output strays: a markdown
    code fence, a sentence of preamble, or an object wrapper. This tolerates
    those, then drops any element that is not a well-formed candidate with valid
    content. Scope is resolved against the chat's context: a project hint binds
    to the current project, but a no-project chat forces global because it cannot
    mint a project memory (spec section 2.1). Duplicates by normalized content
    collapse to the first occurrence, and the result is capped.

    Arguments:
        raw: The model's completion text.
        project_id: The chat's project, or None for a no-project chat.
        max_proposals: Ceiling on returned proposals.

    Returns:
        The validated proposals, order preserved, possibly empty.
    """
    if max_proposals <= 0:
        return []
    items = _extract_array(raw)
    proposals: list[MemoryProposal] = []
    seen: set[str] = set()
    for item in items:
        proposal = _to_proposal(item, project_id=project_id)
        if proposal is None:
            continue
        key = proposal.content.strip().casefold()
        if key in seen:
            continue
        seen.add(key)
        proposals.append(proposal)
        if len(proposals) >= max_proposals:
            break
    return proposals


def _to_proposal(item: Any, *, project_id: ProjectId | None) -> MemoryProposal | None:
    """Build one validated proposal from a parsed array element, or None."""
    if not isinstance(item, dict):
        return None
    content = item.get("content")
    if not isinstance(content, str):
        return None
    content = content.strip()
    try:
        validate_content(content)
    except MemoryValidationError:
        return None

    scope, resolved_project = _resolve_scope(item.get("scope"), project_id)
    try:
        validate_scope_coupling(scope, resolved_project)
    except MemoryValidationError:  # pragma: no cover - _resolve_scope keeps coupling valid
        return None

    rationale = item.get("rationale")
    return MemoryProposal(
        content=content,
        scope=scope,
        project_id=resolved_project,
        source=MemorySource.ASSISTANT,
        rationale=rationale.strip() if isinstance(rationale, str) else "",
    )


def _resolve_scope(hint: Any, project_id: ProjectId | None) -> tuple[MemoryScope, ProjectId | None]:
    """Map a model scope hint onto a coupling-valid (scope, project) pair.

    A no-project chat can only produce global memories, so a project hint there
    downgrades to global rather than fabricating a project id.
    """
    if project_id is not None and isinstance(hint, str) and hint.strip().lower() == "project":
        return MemoryScope.PROJECT, project_id
    return MemoryScope.GLOBAL, None


def _extract_array(raw: str) -> list[Any]:
    """Pull a JSON array out of model output, tolerating fences and preamble."""
    text = raw.strip()
    if text.startswith("```"):
        text = _strip_code_fence(text)
    parsed = _loads_or_none(text)
    if parsed is None:
        start = text.find("[")
        end = text.rfind("]")
        if start != -1 and end > start:
            parsed = _loads_or_none(text[start : end + 1])
    if isinstance(parsed, list):
        return parsed
    if isinstance(parsed, dict):
        return _list_from_object(parsed)
    return []


def _list_from_object(parsed: dict[str, Any]) -> list[Any]:
    """Pull the memories array out of an object-wrapped completion.

    A model that ignores the array-only instruction may wrap its output in an
    object, sometimes alongside a reasoning array. Prefer a list whose elements
    look like proposals (dicts carrying a ``content`` key) so a stray reasoning
    list does not shadow the real one; fall back to the first list otherwise.
    """
    lists = [value for value in parsed.values() if isinstance(value, list)]
    for candidate in lists:
        if any(isinstance(item, dict) and "content" in item for item in candidate):
            return candidate
    return lists[0] if lists else []


def _strip_code_fence(text: str) -> str:
    """Drop a leading ``` or ```json fence and its trailing counterpart."""
    lines = text.splitlines()
    if lines and lines[0].startswith("```"):
        lines = lines[1:]
    if lines and lines[-1].strip().startswith("```"):
        lines = lines[:-1]
    return "\n".join(lines).strip()


def _loads_or_none(text: str) -> Any:
    """json.loads that returns None instead of raising on malformed input.

    ``RecursionError`` is caught alongside the ordinary decode errors: json's
    scanner raises it on pathologically nested input, and capture must degrade to
    no proposals rather than let adversarial model output break the turn.
    """
    try:
        return json.loads(text)
    except (ValueError, TypeError, RecursionError):
        return None


def _render_transcript(history: Iterable[ModelMessage]) -> str:
    """Render the turn as a plain ``role: content`` transcript for the prompt."""
    lines: list[str] = []
    for message in history:
        if message.content:
            lines.append(f"{message.role}: {message.content}")
    return "\n".join(lines)


async def _collect_text(model_client: ModelClient, request: ModelRequest) -> str:
    """Run one completion and concatenate its text deltas."""
    parts: list[str] = []
    async for event in model_client.stream(request):
        if isinstance(event, TextDelta):
            parts.append(event.text)
        elif isinstance(event, Completed):
            break
    return "".join(parts)
