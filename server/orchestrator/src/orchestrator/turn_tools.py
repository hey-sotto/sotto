# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Resolve a turn's tools from the layered policy store (tools.md sections 4.2, 5).

Text and voice turns share this one step so they cannot drift: both read the
applicable ``tool_policy`` rows once, split the registry into callable and
catalog-only tools, and carry the per-scope ``confirm`` overrides and the verified
peer into the turn context, where the dispatcher and the audit trail read them.
"""

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING

from orchestrator.tools import resolve_turn_tools

if TYPE_CHECKING:
    from orchestrator.model.types import TurnContext
    from orchestrator.store import ChatId, ChatStore, ProjectId


def apply_turn_tools(
    ctx: TurnContext,
    store: ChatStore,
    *,
    project_id: ProjectId | None,
    chat_id: ChatId | None,
    peer_id: str | None,
    web_search_configured: bool,
    dispatch_enabled: bool,
) -> None:
    """Fill a turn context's tools, confirm overrides, and peer from stored policy.

    Sets ``enabled_tools`` and ``disabled_tools`` from the layered enablement rows,
    the three ``confirm_overrides_*`` maps from the per-scope confirm rows, and
    ``peer_id`` for audit attribution. With no tool dispatcher (tool dispatch is
    off) nothing can execute, so every exposed tool goes into the catalog-only tier:
    the model is told the tools exist but is never handed a callable schema whose
    calls the loop would silently drop.

    Arguments:
        ctx: The turn context to fill in place.
        store: The chat store holding the ``tool_policy`` rows.
        project_id: The owning project's id, or None.
        chat_id: The chat's id, or None for a chatless turn.
        peer_id: The verified iroh peer NodeId that drove the turn, or None.
        web_search_configured: Whether a web search backend is configured.
        dispatch_enabled: Whether a tool dispatcher exists to run a call.
    """
    policy = store.resolve_tool_policy(project_id=project_id, chat_id=chat_id)
    ctx.enabled_tools, ctx.disabled_tools = resolve_turn_tools(
        policy, web_search_configured=web_search_configured
    )
    ctx.dispatch_enabled = dispatch_enabled
    if not dispatch_enabled:
        ctx.disabled_tools = sorted(
            [*ctx.disabled_tools, *(replace(t, enabled=False) for t in ctx.enabled_tools)],
            key=lambda t: t.name,
        )
        ctx.enabled_tools = []
    ctx.confirm_overrides_chat = dict(policy.confirm_chat)
    ctx.confirm_overrides_project = dict(policy.confirm_project)
    ctx.confirm_overrides_global = dict(policy.confirm_global)
    ctx.peer_id = peer_id


def normalize_peer(raw: str | None) -> str | None:
    """Normalize a raw ``X-Sotto-Peer`` header value to a peer id.

    Arguments:
        raw: The header value the sidecar stamped, or None when absent.

    Returns:
        The stripped peer id, or None when the header is absent or blank.
    """
    return (raw or "").strip() or None
