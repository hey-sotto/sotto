"""Tests for per-project tool override resolution (docs/specs/tools.md section 4.2).

Enablement layers narrowest-wins: a project override beats the global default,
and everything is off by default. This slice resolves the project scope only
(chat-level overrides land with the tool_policy table in a later issue), so a
project that enables an off-by-default tool makes it callable while a project-less
or non-overriding turn leaves it in the visible-only catalog.
"""

from __future__ import annotations

from orchestrator.tools import TOOL_REGISTRY, resolve_tools


def _names(specs: list[object]) -> set[str]:
    """Return the set of tool names in a spec list."""
    return {s.name for s in specs}  # type: ignore[attr-defined]


def test_registry_tools_are_off_by_default() -> None:
    """Every seeded registry tool is disabled until a scope enables it."""
    assert TOOL_REGISTRY, "expected at least one seeded tool"
    assert all(not spec.enabled for spec in TOOL_REGISTRY)


def test_no_overrides_leaves_every_tool_disabled() -> None:
    """A project-less or non-overriding turn keeps all tools catalog-only."""
    enabled, disabled = resolve_tools({})
    assert enabled == []
    assert _names(disabled) == {spec.name for spec in TOOL_REGISTRY}


def test_project_override_promotes_an_off_tool_to_callable() -> None:
    """A project that sets a tool true resolves it into the enabled list."""
    tool = TOOL_REGISTRY[0].name
    enabled, disabled = resolve_tools({tool: True})
    assert tool in _names(enabled)
    assert tool not in _names(disabled)
    # The resolved spec reflects the effective enabled state.
    assert all(spec.enabled for spec in enabled)


def test_project_override_can_force_a_tool_off() -> None:
    """An explicit false override keeps an otherwise-default-off tool disabled."""
    tool = TOOL_REGISTRY[0].name
    enabled, disabled = resolve_tools({tool: False})
    assert tool not in _names(enabled)
    assert tool in _names(disabled)


def test_unknown_override_keys_are_ignored() -> None:
    """An override naming no registered tool does not invent a tool (3.1)."""
    enabled, _disabled = resolve_tools({"no_such_tool": True})
    assert enabled == []


def test_resolution_partitions_the_registry_and_sorts() -> None:
    """Every tool lands in exactly one tier, each sorted by name."""
    overrides = {TOOL_REGISTRY[0].name: True}
    enabled, disabled = resolve_tools(overrides)
    assert _names(enabled).isdisjoint(_names(disabled))
    assert _names(enabled) | _names(disabled) == {spec.name for spec in TOOL_REGISTRY}
    assert [s.name for s in enabled] == sorted(s.name for s in enabled)
    assert [s.name for s in disabled] == sorted(s.name for s in disabled)
