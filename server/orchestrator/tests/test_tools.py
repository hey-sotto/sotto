# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Tests for the canonical tool interface and the two-tier exposure model.

Covers docs/specs/tools.md sections 1 (the SOTTO tool descriptor and its derived
OpenAI function schema), 2 (two-tier exposure: callable functions vs the
visible-only OFF catalog), 5 (the risk enum), and 6 (the v1 toolset).

The descriptor is the single source of truth. The runtime ``ToolSpec`` from
agent-loop.md is *derived* from it, so the two enum vocabularies differ on
purpose: the descriptor speaks ``mac``/``phone`` and ``low``/``medium``/``high``
(tools.md), while the derived spec speaks ``server``/``client`` and
``low``/``med``/``high`` (agent-loop.md).
"""

from __future__ import annotations

import re

import pytest

from orchestrator.store import ResolvedToolPolicy
from orchestrator.tools import (
    DECLARED_TOOLS,
    TOOL_REGISTRY,
    ToolDescriptor,
    effective_enabled,
    is_registered_tool,
    requires_confirmation,
    resolve_exposure,
    resolve_tools,
    resolve_turn_tools,
    to_openai_function,
)

# The v1 toolset, tools.md section 6. The declaration must be exactly this set.
V1_TOOL_NAMES = {
    "send_sms",
    "read_notifications",
    "place_call",
    "set_timer",
    "set_alarm",
    "calendar_read",
    "calendar_write",
    "open_app",
    "start_navigation",
    "share_content",
    "read_clipboard",
    "write_clipboard",
    "get_battery",
    "media_control",
    "toggle_flashlight",
    "toggle_setting",
    "app_control",
    "set_location_mode",
    "web_search",
    "knowledge_search",
}

# Declared in the v1 table but with no executor on this build (tools.md 6.3), so
# the live registry withholds them until they are built.
UNBUILT_TOOL_NAMES = {"knowledge_search"}

# What the live registry carries, and therefore what every exposure surface sees.
AVAILABLE_TOOL_NAMES = V1_TOOL_NAMES - UNBUILT_TOOL_NAMES

_NAME_RE = re.compile(r"^[a-z][a-z0-9_]{0,63}$")


def _by_name(name: str) -> ToolDescriptor:
    """Return the declared descriptor with this name."""
    return next(d for d in DECLARED_TOOLS if d.name == name)


# --- The registry is the v1 toolset (section 6) ------------------------------


def test_declared_tools_are_exactly_the_v1_toolset() -> None:
    """The declaration equals the v1 toolset, no more and no less."""
    assert {d.name for d in DECLARED_TOOLS} == V1_TOOL_NAMES


def test_registry_is_the_available_subset_of_the_declaration() -> None:
    """The live registry drops every tool this build cannot execute (6.3)."""
    assert {d.name for d in TOOL_REGISTRY} == AVAILABLE_TOOL_NAMES
    assert all(d.available for d in TOOL_REGISTRY)


def test_registry_names_are_unique() -> None:
    """Every tool name is a stable, unique machine id."""
    names = [d.name for d in DECLARED_TOOLS]
    assert len(names) == len(set(names))


# --- Declared but unbuilt tools are withheld (section 6.3) -------------------


def test_knowledge_search_is_declared_but_not_available() -> None:
    """knowledge_search stays in the declaration, flagged as not yet built."""
    knowledge = _by_name("knowledge_search")
    assert knowledge.available is False
    assert knowledge not in TOOL_REGISTRY


def test_unbuilt_tool_is_not_a_policy_target() -> None:
    """A toggle cannot be persisted for a tool that cannot run (4.2, 6.3)."""
    assert is_registered_tool("web_search") is True
    for name in UNBUILT_TOOL_NAMES:
        assert is_registered_tool(name) is False


def test_unbuilt_tool_reaches_neither_exposure_tier() -> None:
    """Even policy-enabled, an unbuilt tool is neither callable nor cataloged."""
    exposure = resolve_exposure({"knowledge_search": True}, granted=set(), registry=DECLARED_TOOLS)
    assert "knowledge_search" not in {d.name for d in exposure.callable}
    assert "knowledge_search" not in {d.name for d in exposure.catalog}
    assert "knowledge_search" not in exposure.permission_needed


def test_unbuilt_tool_is_absent_from_the_catalog_prompt() -> None:
    """The model never sees an unbuilt tool it could ask the user to enable."""
    block = resolve_exposure({}, granted=set(), registry=DECLARED_TOOLS).catalog_prompt()
    assert "Search your documents" not in block


def test_resolve_tools_drops_unbuilt_tools_from_both_tiers() -> None:
    """The policy-only split withholds unbuilt tools from any registry given."""
    enabled, disabled = resolve_tools({"knowledge_search": True}, registry=DECLARED_TOOLS)
    names = {s.name for s in enabled} | {s.name for s in disabled}
    assert names == AVAILABLE_TOOL_NAMES


# --- Descriptor field contract (section 1.1) ---------------------------------


def test_every_descriptor_obeys_the_field_contract() -> None:
    """Names match the id regex and parameters are a closed object schema."""
    for d in DECLARED_TOOLS:
        assert _NAME_RE.match(d.name), d.name
        assert d.display_name
        assert d.description and len(d.description) <= 140
        assert d.risk in ("low", "medium", "high")
        assert d.executor in ("mac", "phone")
        assert d.parameters["type"] == "object"
        assert d.parameters["additionalProperties"] is False


def test_phone_tools_carry_a_capability_and_mac_tools_do_not() -> None:
    """capability is required for executor phone, and null for executor mac."""
    for d in DECLARED_TOOLS:
        if d.executor == "phone":
            assert d.capability, d.name
        else:
            assert d.capability is None, d.name


def test_shizuku_tools_are_high_risk_and_report_the_shizuku_capability() -> None:
    """The Shizuku-backed tools are all high risk (section 6.2)."""
    for name in ("toggle_setting", "app_control"):
        d = _by_name(name)
        assert d.risk == "high"
        assert d.capability == "shizuku"


def test_descriptor_rejects_a_bad_name() -> None:
    """A name that breaks the id regex is refused at construction."""
    with pytest.raises(ValueError, match="name"):
        ToolDescriptor(
            name="Bad Name",
            display_name="x",
            description="x",
            risk="low",
            executor="mac",
            backed_by="server",
            capability=None,
            parameters={"type": "object", "properties": {}, "additionalProperties": False},
        )


def test_descriptor_rejects_open_parameters() -> None:
    """parameters must be a closed object schema (additionalProperties false)."""
    with pytest.raises(ValueError, match="parameters"):
        ToolDescriptor(
            name="oops",
            display_name="x",
            description="x",
            risk="low",
            executor="mac",
            backed_by="server",
            capability=None,
            parameters={"type": "object", "properties": {}},
        )


def test_descriptor_rejects_a_phone_tool_without_a_capability() -> None:
    """A phone executor with no capability key is a contract violation."""
    with pytest.raises(ValueError, match="capability"):
        ToolDescriptor(
            name="phone_no_cap",
            display_name="x",
            description="x",
            risk="low",
            executor="phone",
            backed_by="android.permission.X",
            capability=None,
            parameters={"type": "object", "properties": {}, "additionalProperties": False},
        )


def test_descriptor_rejects_a_mac_tool_with_a_capability() -> None:
    """A mac executor must not claim a phone capability key."""
    with pytest.raises(ValueError, match="capability"):
        ToolDescriptor(
            name="mac_with_cap",
            display_name="x",
            description="x",
            risk="low",
            executor="mac",
            backed_by="server",
            capability="sms",
            parameters={"type": "object", "properties": {}, "additionalProperties": False},
        )


# --- Derived OpenAI function schema (section 1.2) ----------------------------


def test_to_openai_function_derives_the_canonical_shape() -> None:
    """A descriptor derives exactly the OpenAI function-calling tool object."""
    fn = to_openai_function(_by_name("send_sms"))
    assert fn["type"] == "function"
    assert fn["function"]["name"] == "send_sms"
    assert fn["function"]["description"] == _by_name("send_sms").description
    # The parameters are carried through verbatim, closed-object and all.
    assert fn["function"]["parameters"] == _by_name("send_sms").parameters
    assert fn["function"]["parameters"]["additionalProperties"] is False


def test_to_openai_function_omits_descriptor_only_metadata() -> None:
    """display_name, risk, executor, capability never cross the model boundary."""
    fn = to_openai_function(_by_name("send_sms"))
    assert set(fn["function"]) == {"name", "description", "parameters"}


# --- resolve_tools: the runtime, policy-only split (used by the loop today) ---


def test_no_overrides_leaves_every_tool_in_the_catalog() -> None:
    """Off by default: with no overrides nothing is callable (section 4.2)."""
    enabled, disabled = resolve_tools({})
    assert enabled == []
    assert {s.name for s in disabled} == AVAILABLE_TOOL_NAMES


def test_project_override_promotes_an_off_tool_to_callable() -> None:
    """A project that sets a tool true resolves it into the callable list."""
    enabled, disabled = resolve_tools({"send_sms": True})
    assert "send_sms" in {s.name for s in enabled}
    assert "send_sms" not in {s.name for s in disabled}


def test_project_override_can_force_a_tool_off() -> None:
    """An explicit false override keeps a default-off tool in the catalog."""
    enabled, disabled = resolve_tools({"send_sms": False})
    assert "send_sms" not in {s.name for s in enabled}
    assert "send_sms" in {s.name for s in disabled}


def test_unknown_override_keys_are_ignored() -> None:
    """An override naming no registered tool does not invent a tool (3.1)."""
    enabled, _disabled = resolve_tools({"no_such_tool": True})
    assert enabled == []


def test_resolution_partitions_the_registry_and_sorts() -> None:
    """Every tool lands in exactly one tier, each sorted by name (section 2.3)."""
    enabled, disabled = resolve_tools({"send_sms": True})
    names = {s.name for s in enabled} | {s.name for s in disabled}
    assert names == AVAILABLE_TOOL_NAMES
    assert {s.name for s in enabled}.isdisjoint({s.name for s in disabled})
    assert [s.name for s in enabled] == sorted(s.name for s in enabled)
    assert [s.name for s in disabled] == sorted(s.name for s in disabled)


def test_resolved_spec_maps_the_descriptor_vocabulary_to_the_runtime_one() -> None:
    """A phone/high descriptor derives a client/high ToolSpec; medium maps to med."""
    (sms,), _ = resolve_tools({"send_sms": True})
    assert sms.executor == "client"
    assert sms.risk == "high"
    assert sms.enabled is True

    (cal,), _ = resolve_tools({"calendar_write": True})
    assert cal.executor == "client"
    assert cal.risk == "med"  # descriptor "medium" maps to the runtime "med"

    (web,), _ = resolve_tools({"web_search": True})
    assert web.executor == "server"  # a mac descriptor derives a server spec


# --- resolve_exposure: the full two-tier model (section 2.1) ------------------


def test_callable_requires_policy_and_capability() -> None:
    """callable = policy_enabled AND capability_available (section 2.1)."""
    # Enabled but the phone has not granted the SMS capability: not callable.
    exposure = resolve_exposure({"send_sms": True}, granted=set())
    assert "send_sms" not in {d.name for d in exposure.callable}
    assert "send_sms" in {d.name for d in exposure.catalog}
    assert "send_sms" in exposure.permission_needed

    # Same policy, now the capability is granted: callable.
    exposure = resolve_exposure({"send_sms": True}, granted={"sms"})
    assert "send_sms" in {d.name for d in exposure.callable}
    assert "send_sms" not in exposure.permission_needed


def test_mac_tools_are_always_capability_available() -> None:
    """A mac-side tool needs no phone grant to be callable (section 2.1)."""
    exposure = resolve_exposure({"web_search": True}, granted=set())
    assert "web_search" in {d.name for d in exposure.callable}


def test_shizuku_tool_is_gated_by_the_shizuku_flag() -> None:
    """A Shizuku tool is callable only when the phone reports shizuku true."""
    off = resolve_exposure({"toggle_setting": True}, granted=set(), shizuku=False)
    assert "toggle_setting" not in {d.name for d in off.callable}
    assert "toggle_setting" in off.permission_needed

    on = resolve_exposure({"toggle_setting": True}, granted=set(), shizuku=True)
    assert "toggle_setting" in {d.name for d in on.callable}


def test_exposure_partitions_the_registry_and_sorts() -> None:
    """Every tool appears in exactly one tier, both sorted by name."""
    exposure = resolve_exposure({"send_sms": True}, granted={"sms"})
    names = {d.name for d in exposure.callable} | {d.name for d in exposure.catalog}
    assert names == AVAILABLE_TOOL_NAMES
    assert {d.name for d in exposure.callable}.isdisjoint({d.name for d in exposure.catalog})
    assert [d.name for d in exposure.callable] == sorted(d.name for d in exposure.callable)
    assert [d.name for d in exposure.catalog] == sorted(d.name for d in exposure.catalog)


def test_permission_needed_only_covers_policy_enabled_ungranted_tools() -> None:
    """A tool that is simply off (not policy-enabled) is not permission_needed."""
    exposure = resolve_exposure({}, granted=set())
    assert exposure.permission_needed == frozenset()


def test_exposure_openai_functions_cover_the_callable_tools() -> None:
    """The exposure derives one OpenAI function per callable tool, sorted."""
    exposure = resolve_exposure({"send_sms": True, "web_search": True}, granted={"sms"})
    fns = exposure.openai_functions()
    assert [f["function"]["name"] for f in fns] == ["send_sms", "web_search"]


def test_exposure_callable_specs_are_runtime_tool_specs() -> None:
    """The callable tools derive runtime ToolSpecs for ModelRequest.tools."""
    exposure = resolve_exposure({"send_sms": True}, granted={"sms"})
    specs = exposure.callable_specs()
    assert [s.name for s in specs] == ["send_sms"]
    assert specs[0].executor == "client"
    assert specs[0].enabled is True


# --- The tier-two catalog block (section 2.2) --------------------------------


def test_catalog_prompt_matches_the_spec_block() -> None:
    """The OFF catalog renders as the comment-style, display-name list (2.2)."""
    exposure = resolve_exposure({}, granted=set())
    block = exposure.catalog_prompt()
    assert block.startswith("# Tools you can SEE but CANNOT use right now")
    assert "# The user must enable these in the SOTTO app" in block
    # display_name and description, not the machine name; sorted by name.
    assert "- Send SMS: Send a text message to a phone number or known contact." in block
    # Ordering follows the machine name (section 2.3), not the display-name text.
    lines = [ln for ln in block.splitlines() if ln.startswith("- ")]
    assert lines == [f"- {d.display_name}: {d.description}" for d in exposure.catalog]


def test_catalog_prompt_annotates_permission_needed_tools() -> None:
    """A policy-enabled but ungranted tool is flagged (permission needed)."""
    exposure = resolve_exposure({"send_sms": True}, granted=set())
    block = exposure.catalog_prompt()
    sms_line = next(ln for ln in block.splitlines() if ln.startswith("- Send SMS:"))
    assert "(permission needed)" in sms_line
    # A tool that is merely off carries no annotation.
    call_line = next(ln for ln in block.splitlines() if ln.startswith("- Place a call:"))
    assert "(permission needed)" not in call_line


def test_catalog_prompt_is_empty_when_nothing_is_off() -> None:
    """With every registry tool callable there is no OFF catalog to render."""
    overrides = dict.fromkeys(V1_TOOL_NAMES, True)
    granted = {d.capability for d in TOOL_REGISTRY if d.capability}
    exposure = resolve_exposure(overrides, granted=granted, shizuku=True)
    assert exposure.catalog == ()
    assert exposure.catalog_prompt() == ""


# --- Risk tiers and the per-use consent flow (section 5) ---------------------


def test_high_risk_tool_requires_confirmation_by_default() -> None:
    """A high-risk tool asks every time with no override (section 5 default)."""
    assert requires_confirmation(_by_name("send_sms")) is True
    assert requires_confirmation(_by_name("place_call")) is True


def test_low_and_medium_tools_do_not_confirm_by_default() -> None:
    """Low and medium tiers default to no confirmation (section 5)."""
    assert requires_confirmation(_by_name("set_timer")) is False
    assert requires_confirmation(_by_name("read_notifications")) is False
    assert requires_confirmation(_by_name("calendar_write")) is False


def test_always_override_escalates_a_medium_tool() -> None:
    """A scope may set "ask every time" on a tool the tier would not confirm."""
    calendar = _by_name("calendar_write")
    assert requires_confirmation(calendar, chat={"calendar_write": "always"}) is True


def test_never_override_downgrades_a_high_risk_tool() -> None:
    """An explicit "never" for the exact scope and tool downgrades high risk."""
    sms = _by_name("send_sms")
    assert requires_confirmation(sms, chat={"send_sms": "never"}) is False


def test_absent_override_falls_through_to_the_tier_default() -> None:
    """An override that names a different tool does not affect this one."""
    sms = _by_name("send_sms")
    assert requires_confirmation(sms, chat={"place_call": "never"}) is True


def test_chat_override_beats_project_and_global() -> None:
    """The narrowest scope wins: chat over project over global (section 4.2)."""
    sms = _by_name("send_sms")
    # chat "never" wins over a broader project "always".
    assert (
        requires_confirmation(
            sms,
            chat={"send_sms": "never"},
            project={"send_sms": "always"},
        )
        is False
    )
    # chat "always" wins over a broader global "never".
    assert (
        requires_confirmation(
            sms,
            chat={"send_sms": "always"},
            global_={"send_sms": "never"},
        )
        is True
    )


def test_project_override_beats_global() -> None:
    """With no chat override, a project override beats the global default."""
    sms = _by_name("send_sms")
    assert (
        requires_confirmation(
            sms,
            project={"send_sms": "never"},
            global_={"send_sms": "always"},
        )
        is False
    )


def test_global_override_applies_when_no_narrower_scope_set() -> None:
    """A global "always" confirms a tool the tier would not (section 4.2)."""
    timer = _by_name("set_timer")
    assert requires_confirmation(timer, global_={"set_timer": "always"}) is True


def test_high_risk_stays_confirmed_without_an_explicit_never() -> None:
    """No override anywhere leaves a high-risk tool confirming (guardrail)."""
    sms = _by_name("send_sms")
    # An unrelated scope entry must not silently downgrade the high tier.
    assert requires_confirmation(sms, project={"place_call": "never"}) is True


def test_null_override_inherits_the_broader_scope() -> None:
    """A None (null) at a narrower scope inherits, not overrides (section 4.2).

    The tool_policy ``confirm`` column is nullable and null means inherit, so a
    store that hydrates a null row as ``{tool: None}`` must fall through to the
    broader scope rather than short-circuit on key presence.
    """
    sms = _by_name("send_sms")
    assert (
        requires_confirmation(
            sms,
            chat={"send_sms": None},
            project={"send_sms": "never"},
        )
        is False
    )
    # A null at every scope falls all the way through to the tier default.
    assert requires_confirmation(sms, chat={"send_sms": None}) is True


# --- resolve_turn_tools: layered policy, narrowest scope wins (tools.md 4.2) ---


def _policy(
    *,
    chat: dict[str, bool] | None = None,
    project: dict[str, bool] | None = None,
    global_: dict[str, bool] | None = None,
) -> ResolvedToolPolicy:
    return ResolvedToolPolicy(
        enabled_chat=chat or {},
        enabled_project=project or {},
        enabled_global=global_ or {},
        confirm_chat={},
        confirm_project={},
        confirm_global={},
    )


def _names(specs: list) -> set[str]:
    return {s.name for s in specs}


def test_global_on_is_callable() -> None:
    enabled, disabled = resolve_turn_tools(
        _policy(global_={"set_timer": True}), web_search_configured=True
    )
    assert "set_timer" in _names(enabled)
    assert "set_timer" not in _names(disabled)


def test_project_off_beats_global_on() -> None:
    enabled, disabled = resolve_turn_tools(
        _policy(global_={"set_timer": True}, project={"set_timer": False}),
        web_search_configured=True,
    )
    assert "set_timer" not in _names(enabled)
    assert "set_timer" in _names(disabled)


def test_project_on_cannot_enable_phone_tool() -> None:
    enabled, disabled = resolve_turn_tools(
        _policy(project={"send_sms": True}), web_search_configured=True
    )
    assert "send_sms" not in _names(enabled)
    assert "send_sms" in _names(disabled)


def test_chat_on_cannot_enable_phone_tool_but_inherits_global() -> None:
    enabled, _ = resolve_turn_tools(
        _policy(chat={"send_sms": True}, global_={"send_sms": True}),
        web_search_configured=True,
    )
    assert "send_sms" in _names(enabled)
    enabled, _ = resolve_turn_tools(_policy(chat={"send_sms": True}), web_search_configured=True)
    assert "send_sms" not in _names(enabled)


def test_project_on_enables_mac_tool() -> None:
    enabled, _ = resolve_turn_tools(
        _policy(project={"web_search": True}), web_search_configured=True
    )
    assert "web_search" in _names(enabled)


def test_chat_off_beats_project_on_for_mac_tool() -> None:
    enabled, disabled = resolve_turn_tools(
        _policy(chat={"web_search": False}, project={"web_search": True}),
        web_search_configured=True,
    )
    assert "web_search" not in _names(enabled)
    assert "web_search" in _names(disabled)


def test_phone_tool_off_at_project_still_applies() -> None:
    enabled, disabled = resolve_turn_tools(
        _policy(project={"send_sms": False}, global_={"send_sms": True}),
        web_search_configured=True,
    )
    assert "send_sms" not in _names(enabled)
    assert "send_sms" in _names(disabled)


def test_web_search_withheld_without_url() -> None:
    enabled, disabled = resolve_turn_tools(
        _policy(global_={"web_search": True}), web_search_configured=False
    )
    assert "web_search" not in _names(enabled)
    assert "web_search" not in _names(disabled)


def test_unavailable_descriptor_never_listed() -> None:
    enabled, disabled = resolve_turn_tools(
        _policy(global_={"knowledge_search": True}),
        web_search_configured=True,
        registry=DECLARED_TOOLS,
    )
    assert "knowledge_search" not in _names(enabled)
    assert "knowledge_search" not in _names(disabled)


def test_turn_tools_partition_and_sort() -> None:
    enabled, disabled = resolve_turn_tools(
        _policy(global_={"set_timer": True, "web_search": True}), web_search_configured=True
    )
    assert _names(enabled) | _names(disabled) == AVAILABLE_TOOL_NAMES
    assert _names(enabled).isdisjoint(_names(disabled))
    assert [s.name for s in enabled] == sorted(_names(enabled))
    assert [s.name for s in disabled] == sorted(_names(disabled))


def test_effective_enabled_defaults_off() -> None:
    by_name = {d.name: d for d in TOOL_REGISTRY}
    assert effective_enabled(by_name["set_timer"], _policy()) is False
    assert effective_enabled(by_name["set_timer"], _policy(global_={"set_timer": True})) is True
