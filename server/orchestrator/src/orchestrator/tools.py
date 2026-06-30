"""The canonical tool registry and per-turn enablement resolution.

The orchestrator owns the canonical tool registry and the enablement policy
(docs/specs/tools.md sections 1 and 4). This module holds the seed registry and
``resolve_tools``, which layers a project's ``tool_overrides`` over the
global default to split the registry into the two tiers a turn exposes: the
callable functions and the visible-only OFF catalog.

Everything is off by default (design section 12): a fresh install can talk and
answer, nothing more. A project may enable a tool the global default leaves off.
Chat-level overrides and the full ``tool_policy`` store land with a later issue;
this slice resolves the project scope only.
"""

from __future__ import annotations

from dataclasses import replace

from orchestrator.model.types import ToolSpec

# The seed registry. Every tool is off by default; a scope must opt it in. These
# mirror the design's worked examples (the SMS and call tools a "Work" project
# might enable). The full descriptor set is owned by the tools issues; this is
# the minimal real registry the project-scoping slice resolves against.
TOOL_REGISTRY: list[ToolSpec] = [
    ToolSpec(
        name="place_call",
        description="Start a phone call to a number or known contact.",
        parameters={
            "type": "object",
            "properties": {"target": {"type": "string"}},
            "required": ["target"],
        },
        executor="client",
        risk="high",
        enabled=False,
    ),
    ToolSpec(
        name="send_sms",
        description="Send a text message to a phone number or known contact.",
        parameters={
            "type": "object",
            "properties": {
                "target": {"type": "string"},
                "body": {"type": "string"},
            },
            "required": ["target", "body"],
        },
        executor="client",
        risk="high",
        enabled=False,
    ),
]


def resolve_tools(
    overrides: dict[str, bool],
    *,
    registry: list[ToolSpec] | None = None,
) -> tuple[list[ToolSpec], list[ToolSpec]]:
    """Split the registry into callable and catalog-only tools for one turn.

    Enablement is resolved per tool as ``project_override else global_default``,
    with the global default being the registry ``enabled`` flag (off by default).
    Unknown override keys are ignored: the orchestrator stores overrides verbatim
    and does not invent a tool that is not in the registry (data-and-rest.md 3.1).
    Both tiers are returned sorted by name so prompt composition is deterministic.

    Arguments:
        overrides: The owning project's ``tool_overrides`` (tool id to bool), or
            an empty mapping for a project-less or non-overriding turn.
        registry: The candidate tools; defaults to the seed ``TOOL_REGISTRY``.

    Returns:
        A pair ``(enabled, disabled)`` of resolved tool specs. Each spec carries
        its effective ``enabled`` state, and the two lists partition the registry.
    """
    tools = TOOL_REGISTRY if registry is None else registry
    enabled: list[ToolSpec] = []
    disabled: list[ToolSpec] = []
    for spec in tools:
        is_on = overrides.get(spec.name, spec.enabled)
        target = enabled if is_on else disabled
        target.append(replace(spec, enabled=is_on))
    enabled.sort(key=lambda t: t.name)
    disabled.sort(key=lambda t: t.name)
    return enabled, disabled
