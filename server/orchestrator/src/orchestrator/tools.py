# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""The canonical tool interface, the v1 registry, and two-tier exposure.

The orchestrator owns the single source of truth for tools: the **SOTTO tool
descriptor** (docs/specs/tools.md section 1.1). Every tool is defined once as a
:class:`ToolDescriptor`; both the OpenAI function schema handed to the model
(section 1.2) and the runtime :class:`~orchestrator.model.types.ToolSpec` the
agent loop consumes (agent-loop.md section 3.2) are *derived* from it. The two
vocabularies differ on purpose: the descriptor speaks ``mac``/``phone`` and
``low``/``medium``/``high``; the derived spec speaks ``server``/``client`` and
``low``/``med``/``high``. :func:`to_spec` is the one place that maps between them.

The v1 table (section 6) is declared once in :data:`DECLARED_TOOLS`; the live
:data:`TOOL_REGISTRY` is its ``available`` subset. A tool the spec declares but
this build cannot execute (no executor exists yet) is declared with
``available=False`` and withheld from every surface: the catalog route, policy
validation, and both exposure tiers (section 6.3). The point is that a tool the
model can see is a tool the model could get an answer from, so an unbuilt tool is
never named to it and never offered as a toggle the user could turn on.

Two-tier exposure (section 2) is resolved per turn. A tool is callable only when
it is both policy-enabled and its capability is available on the phone
(``callable = policy_enabled AND capability_available``); everything else is
injected into the prompt as a visible-only OFF catalog of display name and
one-line description. Everything is off by default (design section 12): a fresh
install can talk and answer, nothing more.

:func:`resolve_turn_tools` is the per-turn split the agent loop uses: enablement
comes from the layered policy rows (the capability handshake that feeds granted
capabilities lands with a later issue, so until then the runtime treats a
policy-enabled tool as callable).
:func:`resolve_exposure` is the full section 2 model, capability gate included.

:func:`requires_confirmation` is the per-use consent decision (section 5): a
high-risk tool asks every time by default, and a per-scope ``confirm`` override
(resolved chat-over-project-over-global, section 4.2) can escalate a lower tier or
downgrade a high one. The orchestrator computes it and ships it to the phone in
``tool.invoke.requires_confirmation`` (section 3.3).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Literal

from orchestrator.model.types import ConfirmPolicy, RiskTier, ToolExecutor, ToolSpec

if TYPE_CHECKING:
    from orchestrator.store import ResolvedToolPolicy

type DescriptorExecutor = Literal["mac", "phone"]
type DescriptorRisk = Literal["low", "medium", "high"]

# ``resolve_turn_tools`` is the live per-turn split the agent loop uses. The
# capability-gated exposure API below (``resolve_exposure``, ``ToolExposure`` and
# its methods, ``to_openai_function``, ``_capability_available``) is the intended
# replacement that lands with the capability handshake (docs/specs/tools.md
# section 2); until that slice wires it in, production code calls
# ``resolve_turn_tools`` and these symbols are exercised only by tests. They are transitional
# scaffolding, not a parallel API to maintain indefinitely.

# Stable machine-id shape for a tool name (tools.md section 1.1).
_NAME_RE = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
_MAX_DESCRIPTION = 140

# The descriptor risk vocabulary maps onto the runtime ToolSpec vocabulary. Only
# "medium" differs ("med"); the others are identical, so the mapping is explicit
# rather than clever.
_RISK_TO_RUNTIME: dict[DescriptorRisk, RiskTier] = {
    "low": "low",
    "medium": "med",
    "high": "high",
}
_EXECUTOR_TO_RUNTIME: dict[DescriptorExecutor, ToolExecutor] = {
    "mac": "server",
    "phone": "client",
}

# The Shizuku bridge is reported as a single boolean in caps.report, not as a
# member of the granted capability set, so tools that lean on it use this key
# and are gated by that flag rather than by set membership (tools.md 4.3, 6.2).
_SHIZUKU_CAPABILITY = "shizuku"


@dataclass(frozen=True, slots=True)
class ToolDescriptor:
    """The SOTTO tool descriptor: the single source of truth for one tool.

    Defined once in the orchestrator; the OpenAI function schema (section 1.2)
    and the runtime ``ToolSpec`` are both derived from it. Construction validates
    the field contract in tools.md section 1.1 so a malformed tool cannot enter
    the registry.

    Arguments:
        name: Stable snake_case machine id matching ``^[a-z][a-z0-9_]{0,63}$``.
            This is the function name the model calls.
        display_name: Human label for the app UI and the OFF catalog.
        description: One imperative sentence, no markdown, under 140 characters.
            Used verbatim as both the function description and the catalog blurb.
        risk: One of ``low``, ``medium``, ``high`` (section 5).
        executor: ``phone`` round-trips to the device, ``mac`` runs in the
            orchestrator.
        backed_by: The concrete OS permission, Shizuku capability, or ``server``
            for a Mac-side tool. Audit and documentation only.
        capability: The capability key the phone reports as granted. Required for
            ``executor == "phone"`` and null for ``executor == "mac"``.
        parameters: A closed JSON Schema object (``type: object`` with
            ``additionalProperties: false``).
        available: Whether this build can actually execute the tool. A tool the
            spec declares but nothing implements yet is declared with False, which
            withholds it from the live registry and therefore from every exposure
            surface (tools.md section 6.3), so the model is never told about a
            tool that could only ever answer ``unavailable``.
    """

    name: str
    display_name: str
    description: str
    risk: DescriptorRisk
    executor: DescriptorExecutor
    backed_by: str
    capability: str | None
    parameters: dict[str, Any]
    available: bool = True

    def __post_init__(self) -> None:
        """Validate the descriptor against the section 1.1 field contract."""
        if not _NAME_RE.match(self.name):
            raise ValueError(f"tool name {self.name!r} must match {_NAME_RE.pattern}")
        if self.risk not in _RISK_TO_RUNTIME:
            raise ValueError(f"tool {self.name}: risk {self.risk!r} is not a valid tier")
        if self.executor not in _EXECUTOR_TO_RUNTIME:
            raise ValueError(f"tool {self.name}: executor {self.executor!r} is invalid")
        if not self.description or len(self.description) > _MAX_DESCRIPTION:
            raise ValueError(f"tool {self.name}: description must be 1..{_MAX_DESCRIPTION} chars")
        if self.parameters.get("type") != "object":
            raise ValueError(f"tool {self.name}: parameters must be a JSON Schema object")
        if self.parameters.get("additionalProperties") is not False:
            raise ValueError(f"tool {self.name}: parameters must set additionalProperties false")
        if self.executor == "phone" and not self.capability:
            raise ValueError(f"tool {self.name}: a phone tool must declare a capability")
        if self.executor == "mac" and self.capability is not None:
            raise ValueError(f"tool {self.name}: a mac tool must not declare a capability")


def _params(properties: dict[str, Any], required: list[str] | None = None) -> dict[str, Any]:
    """Build a closed OpenAI-shape parameter schema (tools.md section 1.1)."""
    schema: dict[str, Any] = {
        "type": "object",
        "properties": properties,
        "additionalProperties": False,
    }
    if required:
        schema["required"] = required
    return schema


# The v1 toolset as declared by tools.md section 6, including the tools this build
# cannot execute yet (``available=False``, section 6.3). Every tool is off by
# default; a scope must opt it in. The sample schemas from section 6.1 are
# reproduced verbatim; the rest are the full schemas the spec delegates to the
# registry. Use :data:`TOOL_REGISTRY`, not this list, for anything user-facing.
DECLARED_TOOLS: list[ToolDescriptor] = [
    ToolDescriptor(
        name="send_sms",
        display_name="Send SMS",
        description="Send a text message to a phone number or known contact.",
        risk="high",
        executor="phone",
        backed_by="android.permission.SEND_SMS",
        capability="sms",
        parameters=_params(
            {
                "to": {
                    "type": "string",
                    "description": (
                        "Recipient: a phone number in E.164 form, a contact name, or a "
                        "choice label from an earlier ambiguous answer, for example "
                        '"Mom (mobile)" or "Mom (mobile, #2)".'
                    ),
                },
                "body": {"type": "string", "description": "Message text. Plain text only."},
            },
            ["to", "body"],
        ),
    ),
    ToolDescriptor(
        name="read_notifications",
        display_name="Read notifications",
        description="Read the device's recent notifications.",
        risk="medium",
        executor="phone",
        backed_by="notification listener",
        capability="notifications",
        parameters=_params(
            {
                "limit": {
                    "type": "integer",
                    "minimum": 1,
                    "description": "Maximum number of recent notifications to return.",
                }
            }
        ),
    ),
    ToolDescriptor(
        name="place_call",
        display_name="Place a call",
        description="Start a phone call to a number or known contact.",
        risk="high",
        executor="phone",
        backed_by="android.permission.CALL_PHONE",
        capability="phone_call",
        parameters=_params(
            {
                "to": {
                    "type": "string",
                    "description": (
                        "Who to call: a phone number in E.164 form, a contact name, or a "
                        "choice label from an earlier ambiguous answer, for example "
                        '"Mom (mobile)" or "Mom (mobile, #2)".'
                    ),
                }
            },
            ["to"],
        ),
    ),
    ToolDescriptor(
        name="set_timer",
        display_name="Set a timer",
        description="Set a countdown timer.",
        risk="low",
        executor="phone",
        backed_by="AlarmManager",
        capability="alarms",
        parameters=_params(
            {
                "duration_seconds": {
                    "type": "integer",
                    "minimum": 1,
                    "description": "Timer length in seconds.",
                },
                "label": {"type": "string", "description": "Optional label for the timer."},
            },
            ["duration_seconds"],
        ),
    ),
    ToolDescriptor(
        name="set_alarm",
        display_name="Set an alarm",
        description="Set an alarm for a specific time of day.",
        risk="low",
        executor="phone",
        backed_by="AlarmManager",
        capability="alarms",
        parameters=_params(
            {
                "time": {
                    "type": "string",
                    "description": "Alarm time as 24-hour HH:MM, or an ISO 8601 datetime.",
                },
                "label": {"type": "string", "description": "Optional label for the alarm."},
            },
            ["time"],
        ),
    ),
    ToolDescriptor(
        name="calendar_read",
        display_name="Read calendar",
        description="Read events from the device calendar.",
        risk="low",
        executor="phone",
        backed_by="android.permission.READ_CALENDAR",
        capability="calendar_read",
        parameters=_params(
            {
                "start": {"type": "string", "description": "ISO 8601 start of the range."},
                "end": {"type": "string", "description": "ISO 8601 end of the range."},
            }
        ),
    ),
    ToolDescriptor(
        name="calendar_write",
        display_name="Write calendar",
        description="Create an event on the device calendar.",
        risk="medium",
        executor="phone",
        backed_by="android.permission.WRITE_CALENDAR",
        capability="calendar_write",
        parameters=_params(
            {
                "title": {"type": "string", "description": "Event title."},
                "start": {"type": "string", "description": "ISO 8601 start datetime."},
                "end": {"type": "string", "description": "ISO 8601 end datetime."},
                "location": {"type": "string", "description": "Optional event location."},
            },
            ["title", "start"],
        ),
    ),
    ToolDescriptor(
        name="open_app",
        display_name="Open an app",
        description="Open an installed app by name.",
        risk="low",
        executor="phone",
        backed_by="Android intent",
        capability="intents",
        parameters=_params(
            {"app": {"type": "string", "description": "App display name or package id."}},
            ["app"],
        ),
    ),
    ToolDescriptor(
        name="start_navigation",
        display_name="Start navigation",
        description="Start turn-by-turn navigation to a destination.",
        risk="low",
        executor="phone",
        backed_by="Android intent",
        capability="intents",
        parameters=_params(
            {"destination": {"type": "string", "description": "Where to navigate to."}},
            ["destination"],
        ),
    ),
    ToolDescriptor(
        name="share_content",
        display_name="Share content",
        description="Share text or a link through the Android share sheet.",
        risk="low",
        executor="phone",
        backed_by="Android intent",
        capability="intents",
        parameters=_params(
            {"content": {"type": "string", "description": "The text or URL to share."}},
            ["content"],
        ),
    ),
    ToolDescriptor(
        name="read_clipboard",
        display_name="Read clipboard",
        description="Read the current clipboard contents.",
        risk="medium",
        executor="phone",
        backed_by="clipboard API",
        capability="clipboard_read",
        parameters=_params({}),
    ),
    ToolDescriptor(
        name="write_clipboard",
        display_name="Write clipboard",
        description="Copy text to the clipboard.",
        risk="low",
        executor="phone",
        backed_by="clipboard API",
        capability="clipboard_write",
        parameters=_params(
            {"text": {"type": "string", "description": "Text to place on the clipboard."}},
            ["text"],
        ),
    ),
    ToolDescriptor(
        name="get_battery",
        display_name="Battery status",
        description="Report the current battery level and charging state.",
        risk="low",
        executor="phone",
        backed_by="native API",
        capability="device_status",
        parameters=_params({}),
    ),
    ToolDescriptor(
        name="media_control",
        display_name="Control media playback",
        description="Control media playback such as play, pause, or skip.",
        risk="low",
        executor="phone",
        backed_by="media session",
        capability="media",
        parameters=_params(
            {
                "action": {
                    "type": "string",
                    "enum": ["play", "pause", "next", "previous", "stop"],
                    "description": "The playback action to perform.",
                }
            },
            ["action"],
        ),
    ),
    ToolDescriptor(
        name="toggle_flashlight",
        display_name="Toggle flashlight",
        description="Turn the camera flashlight on or off.",
        risk="low",
        executor="phone",
        backed_by="camera flash API",
        capability="flashlight",
        parameters=_params(
            {"on": {"type": "boolean", "description": "True to turn the light on, false off."}},
            ["on"],
        ),
    ),
    ToolDescriptor(
        name="toggle_setting",
        display_name="Toggle a system setting",
        description="Change a device setting such as Wi-Fi or Bluetooth.",
        risk="high",
        executor="phone",
        backed_by="Shizuku",
        capability="shizuku",
        parameters=_params(
            {
                "setting": {
                    "type": "string",
                    "description": "The system setting to change, for example wifi or bluetooth.",
                },
                "enabled": {"type": "boolean", "description": "The desired on or off state."},
            },
            ["setting", "enabled"],
        ),
    ),
    ToolDescriptor(
        name="app_control",
        display_name="Control an app",
        description="Force stop or launch an app via the Shizuku bridge.",
        risk="high",
        executor="phone",
        backed_by="Shizuku",
        capability="shizuku",
        parameters=_params(
            {
                "app": {"type": "string", "description": "The app package id."},
                "action": {
                    "type": "string",
                    "enum": ["force_stop", "launch"],
                    "description": "The control action to perform.",
                },
            },
            ["app", "action"],
        ),
    ),
    ToolDescriptor(
        name="set_location_mode",
        display_name="Change location mode",
        description="Change the device location mode.",
        risk="high",
        executor="phone",
        backed_by="Shizuku or android.permission.ACCESS_FINE_LOCATION",
        capability="location",
        parameters=_params(
            {
                "mode": {
                    "type": "string",
                    "enum": ["off", "battery_saving", "high_accuracy"],
                    "description": "The location mode to switch to.",
                }
            },
            ["mode"],
        ),
    ),
    ToolDescriptor(
        name="web_search",
        display_name="Search the web",
        description="Search the web for current information.",
        risk="low",
        executor="mac",
        backed_by="server",
        capability=None,
        parameters=_params(
            {
                "query": {"type": "string", "description": "The search query."},
                "max_results": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 10,
                    "default": 5,
                    "description": "Maximum number of results to return.",
                },
            },
            ["query"],
        ),
    ),
    # Declared by the spec but unbuilt: the document store and RAG index it would
    # search do not exist yet (the design defers attachments and RAG past 1.0), so
    # there is no in-process executor for it. Withheld from every exposure surface
    # until one lands; flipping ``available`` to True is the whole re-enablement.
    ToolDescriptor(
        name="knowledge_search",
        display_name="Search your documents",
        description="Search your own documents and notes on the Mac.",
        risk="low",
        executor="mac",
        backed_by="server",
        capability=None,
        parameters=_params(
            {
                "query": {"type": "string", "description": "The search query."},
                "max_results": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 10,
                    "default": 5,
                    "description": "Maximum number of results to return.",
                },
            },
            ["query"],
        ),
        available=False,
    ),
]

# The live registry: the declared tools this build can actually execute. Every
# user-facing and model-facing surface reads this one (the catalog route, policy
# validation, and both exposure tiers), so a declared-but-unbuilt tool is never
# offered as a toggle and never named to the model (tools.md section 6.3).
TOOL_REGISTRY: list[ToolDescriptor] = [d for d in DECLARED_TOOLS if d.available]


def to_openai_function(descriptor: ToolDescriptor) -> dict[str, Any]:
    """Derive the OpenAI function-calling tool object for an enabled tool.

    Produces exactly the tools.md section 1.2 shape: the descriptor-only metadata
    (display name, risk, executor, capability) never crosses the model boundary,
    only the machine name, description, and the closed parameter schema.

    Arguments:
        descriptor: The source-of-truth tool descriptor.

    Returns:
        The ``{"type": "function", "function": {...}}`` object to place in the
        model request ``tools`` array.
    """
    return {
        "type": "function",
        "function": {
            "name": descriptor.name,
            "description": descriptor.description,
            "parameters": descriptor.parameters,
        },
    }


def to_spec(descriptor: ToolDescriptor, *, enabled: bool) -> ToolSpec:
    """Derive the runtime ``ToolSpec`` the agent loop consumes.

    Maps the descriptor's ``mac``/``phone`` executor and ``low``/``medium``/
    ``high`` risk onto the runtime ``server``/``client`` and ``low``/``med``/
    ``high`` vocabularies (agent-loop.md section 3.2).

    Arguments:
        descriptor: The source-of-truth tool descriptor.
        enabled: Whether this tool is callable on the turn being assembled.

    Returns:
        The derived ``ToolSpec``.
    """
    return ToolSpec(
        name=descriptor.name,
        description=descriptor.description,
        parameters=descriptor.parameters,
        executor=_EXECUTOR_TO_RUNTIME[descriptor.executor],
        risk=_RISK_TO_RUNTIME[descriptor.risk],
        enabled=enabled,
    )


def _capability_available(descriptor: ToolDescriptor, granted: set[str], shizuku: bool) -> bool:
    """Return whether the phone can actually run this tool (tools.md section 2.1).

    A Mac-side tool is always available. A phone tool needs its capability
    granted; a Shizuku-backed tool is gated by the separate ``shizuku`` flag from
    ``caps.report`` rather than by membership in ``granted`` (section 4.3).
    """
    if descriptor.executor == "mac":
        return True
    if descriptor.capability == _SHIZUKU_CAPABILITY:
        return shizuku
    return descriptor.capability in granted


# Registry indexed by tool name, for O(1) descriptor lookup off a runtime spec.
_REGISTRY_BY_NAME: dict[str, ToolDescriptor] = {d.name: d for d in TOOL_REGISTRY}


def is_registered_tool(tool_name: str) -> bool:
    """Return whether ``tool_name`` names a tool in the canonical registry.

    Used by the policy write-through surface to reject an unknown tool name before
    it is persisted, so a typo cannot create an orphan ``tool_policy`` row (tools.md
    section 4.2, where ``tool_name`` is a registry ``name``).

    Arguments:
        tool_name: The candidate tool name.

    Returns:
        True when the name is in :data:`TOOL_REGISTRY`.
    """
    return tool_name in _REGISTRY_BY_NAME


def is_phone_tool(tool_name: str) -> bool:
    """Return whether ``tool_name`` is a registered tool that runs on the phone.

    A phone tool can only be switched on at global scope, because ``tool.invoke``
    carries no project for the phone to check (see :func:`effective_enabled`).

    Arguments:
        tool_name: The candidate tool name.

    Returns:
        True when the name is in :data:`TOOL_REGISTRY` with ``executor == "phone"``.
    """
    descriptor = _REGISTRY_BY_NAME.get(tool_name)
    return descriptor is not None and descriptor.executor == "phone"


def capability_available(tool_name: str, *, granted: set[str], shizuku: bool) -> bool:
    """Return whether the phone can currently run a tool by name (tools.md 2.1).

    The dispatch-time counterpart to the prompt-compose gate: the control channel
    holds a runtime :class:`~orchestrator.model.types.ToolSpec` (which carries no
    capability key), so it resolves the descriptor by name and applies the same
    ``capability_available`` rule before it round-trips a client call. A Mac-side
    tool is always available; an unknown tool name is treated as unavailable.

    Arguments:
        tool_name: The registry ``name`` of the tool being dispatched.
        granted: The capability keys the phone reported as granted (``caps.report``).
        shizuku: Whether the phone's Shizuku bridge is authorized.

    Returns:
        True when the phone holds the capability this tool needs.
    """
    descriptor = _REGISTRY_BY_NAME.get(tool_name)
    if descriptor is None:
        return False
    return _capability_available(descriptor, granted, shizuku)


def gated_tools(report: tuple[set[str], bool] | None) -> frozenset[str]:
    """Return the phone tools a ``caps.report`` leaves unavailable (tools.md 2.1).

    The compose-time gate hides these when they are policy-enabled, so a change in
    this set is a change in the prompt's tool block. No report gates nothing.

    Arguments:
        report: The phone's ``(granted, shizuku)``, or None when it has not reported.

    Returns:
        The registry names of the phone tools the report does not grant.
    """
    if report is None:
        return frozenset()
    granted, shizuku = report
    return frozenset(
        d.name
        for d in TOOL_REGISTRY
        if d.available and not _capability_available(d, granted, shizuku)
    )


@dataclass(frozen=True, slots=True)
class ToolExposure:
    """The two-tier split for one turn (tools.md section 2).

    Arguments:
        callable: The tools passed to the model as callable functions
            (``policy_enabled AND capability_available``), sorted by name.
        catalog: The visible-only OFF tools folded into the system prompt as
            display name and one-line description, sorted by name.
        permission_needed: The subset of the catalog that is policy-enabled but
            blocked only by a missing capability, annotated in the prompt so the
            model asks the user to finish granting the permission.
    """

    callable: tuple[ToolDescriptor, ...] = ()
    catalog: tuple[ToolDescriptor, ...] = ()
    permission_needed: frozenset[str] = field(default_factory=frozenset)

    def openai_functions(self) -> list[dict[str, Any]]:
        """Derive one OpenAI function object per callable tool (section 1.2)."""
        return [to_openai_function(d) for d in self.callable]

    def callable_specs(self) -> list[ToolSpec]:
        """Derive the runtime ``ToolSpec`` list for ``ModelRequest.tools``."""
        return [to_spec(d, enabled=True) for d in self.callable]

    def catalog_prompt(self) -> str:
        """Render the tier-two OFF catalog block (tools.md section 2.2).

        Returns the comment-style, plain-list block of display names and
        descriptions, sorted by name, with ``(permission needed)`` appended to
        any tool that is policy-enabled but not yet granted. Returns an empty
        string when there is nothing to show, so the caller omits the section.
        """
        if not self.catalog:
            return ""
        lines = [
            "# Tools you can SEE but CANNOT use right now",
            "# The user must enable these in the Sotto app (Tools screen)."
            " Do not attempt to call them.",
        ]
        for descriptor in self.catalog:
            suffix = " (permission needed)" if descriptor.name in self.permission_needed else ""
            lines.append(f"- {descriptor.display_name}: {descriptor.description}{suffix}")
        return "\n".join(lines)


def resolve_exposure(
    overrides: dict[str, bool],
    *,
    granted: set[str],
    shizuku: bool = False,
    registry: list[ToolDescriptor] | None = None,
) -> ToolExposure:
    """Resolve the full two-tier exposure for one turn (tools.md section 2).

    A tool is callable only when it is both policy-enabled and its capability is
    available (``callable = policy_enabled AND capability_available``). Everything
    else falls to the OFF catalog; a policy-enabled tool blocked only by a missing
    capability is additionally flagged as ``permission_needed``. Both tiers are
    sorted by name and partition the registry (section 2.3).

    Arguments:
        overrides: The resolved per-tool enablement (tool name to bool). A tool
            absent from the mapping is off by default (section 4.2).
        granted: The capability keys the phone currently holds (``caps.report``).
        shizuku: Whether the phone's Shizuku bridge is authorized.
        registry: The candidate descriptors; defaults to ``TOOL_REGISTRY``. A
            descriptor with ``available=False`` is skipped whatever list is passed
            (section 6.3), so an unbuilt tool reaches neither tier.

    Returns:
        The :class:`ToolExposure` for the turn.
    """
    tools = TOOL_REGISTRY if registry is None else registry
    callable_tools: list[ToolDescriptor] = []
    catalog: list[ToolDescriptor] = []
    permission_needed: set[str] = set()
    for descriptor in tools:
        if not descriptor.available:
            continue
        policy_enabled = overrides.get(descriptor.name, False)
        if policy_enabled and _capability_available(descriptor, granted, shizuku):
            callable_tools.append(descriptor)
        else:
            catalog.append(descriptor)
            if policy_enabled:
                permission_needed.add(descriptor.name)
    callable_tools.sort(key=lambda d: d.name)
    catalog.sort(key=lambda d: d.name)
    return ToolExposure(
        callable=tuple(callable_tools),
        catalog=tuple(catalog),
        permission_needed=frozenset(permission_needed),
    )


def effective_enabled(descriptor: ToolDescriptor, policy: ResolvedToolPolicy) -> bool:
    """Decide whether one tool is callable on a turn, from layered policy.

    The narrowest scope that states a verdict wins (chat, then project, then
    global, else off). A phone tool is the exception: it only runs where the
    owner granted it on the phone, so a chat or project ``True`` is treated as
    absent (inherit) and cannot widen access; a ``False`` at any scope still
    narrows it.

    Arguments:
        descriptor: The tool being resolved.
        policy: The per-scope enablement rows applicable to the turn.

    Returns:
        True when the tool is enabled for the turn.
    """
    name = descriptor.name
    phone = descriptor.executor == "phone"
    for scope in (policy.enabled_chat, policy.enabled_project):
        verdict = scope.get(name)
        if verdict is None or (phone and verdict):
            continue
        return verdict
    return policy.enabled_global.get(name, False)


def is_withheld(descriptor: ToolDescriptor, *, web_search_configured: bool) -> bool:
    """Whether a tool is withheld from the model and from effective policy.

    ``web_search`` is withheld when no search backend is configured, so the model
    is never told about a tool that could only fail. This is the one copy of that
    rule: the turn resolver and the effective-policy route both call it.

    Arguments:
        descriptor: The registry descriptor to test.
        web_search_configured: Whether a web search backend is configured.

    Returns:
        True when the tool must not be offered or reported as callable.
    """
    return descriptor.name == "web_search" and not web_search_configured


def resolve_turn_tools(
    policy: ResolvedToolPolicy,
    *,
    web_search_configured: bool,
    registry: list[ToolDescriptor] | None = None,
) -> tuple[list[ToolSpec], list[ToolSpec]]:
    """Split the registry into callable and catalog-only specs for one turn.

    Enablement comes from :func:`effective_enabled`. ``web_search`` is withheld
    from both tiers when no search backend is configured, so the model is never
    told about a tool that could only fail. Both tiers are sorted by name so
    prompt composition is deterministic.

    Arguments:
        policy: The per-scope enablement rows applicable to the turn.
        web_search_configured: Whether a web search backend is configured.
        registry: The candidate descriptors; defaults to ``TOOL_REGISTRY``. A
            descriptor with ``available=False`` is skipped whatever list is passed
            (section 6.3).

    Returns:
        A pair ``(enabled, disabled)`` of runtime ``ToolSpec``s that partition
        the exposed registry, each sorted by name.
    """
    tools = TOOL_REGISTRY if registry is None else registry
    enabled: list[ToolSpec] = []
    disabled: list[ToolSpec] = []
    for descriptor in tools:
        if not descriptor.available:
            continue
        if is_withheld(descriptor, web_search_configured=web_search_configured):
            continue
        is_on = effective_enabled(descriptor, policy)
        target = enabled if is_on else disabled
        target.append(to_spec(descriptor, enabled=is_on))
    enabled.sort(key=lambda t: t.name)
    disabled.sort(key=lambda t: t.name)
    return enabled, disabled


def _resolve_confirm_override(
    tool_name: str,
    *,
    chat: dict[str, ConfirmPolicy | None] | None,
    project: dict[str, ConfirmPolicy | None] | None,
    global_: dict[str, ConfirmPolicy | None] | None,
) -> ConfirmPolicy | None:
    """Layer the confirm overrides narrowest-wins (tools.md sections 4.2, 5).

    Chat beats project beats global. Both an absent key and a ``None`` value mean
    inherit, matching the nullable ``tool_policy.confirm`` column where null is
    "use the broader scope, then the tier default": resolution walks from the
    narrowest scope outward and returns the first non-null ``confirm`` set for
    this tool, or ``None`` when no scope sets one.
    """
    for scope in (chat, project, global_):
        if scope is not None and scope.get(tool_name) is not None:
            return scope[tool_name]
    return None


def _confirm_decision(
    tool_name: str,
    *,
    high_risk: bool,
    chat: dict[str, ConfirmPolicy | None] | None,
    project: dict[str, ConfirmPolicy | None] | None,
    global_: dict[str, ConfirmPolicy | None] | None,
) -> bool:
    """Resolve the per-use consent decision (tools.md section 5), one source.

    A per-scope ``confirm`` override wins when set, resolved narrowest-first
    (chat over project over global); otherwise the tier default applies and only a
    high-risk tool confirms. Both the descriptor-based
    :func:`requires_confirmation` and the runtime :func:`requires_confirmation_spec`
    delegate here so the security-critical rule lives in exactly one place.
    """
    override = _resolve_confirm_override(tool_name, chat=chat, project=project, global_=global_)
    if override == "always":
        return True
    if override == "never":
        return False
    return high_risk


def requires_confirmation(
    descriptor: ToolDescriptor,
    *,
    chat: dict[str, ConfirmPolicy | None] | None = None,
    project: dict[str, ConfirmPolicy | None] | None = None,
    global_: dict[str, ConfirmPolicy | None] | None = None,
) -> bool:
    """Resolve whether one tool call needs explicit human consent (section 5).

    The consent decision the orchestrator owns and ships to the phone in
    ``tool.invoke.requires_confirmation`` (tools.md section 3.3). A per-scope
    ``confirm`` override wins when set, resolved with the same
    chat-over-project-over-global precedence as enablement (section 4.2);
    otherwise the tier default applies and only the ``high`` tier confirms.

    A scope may escalate (set a lower tier to ``always``). A high-risk tool stays
    confirmed unless the user has explicitly set ``never`` for that exact scope
    and tool: with no override anywhere it falls through to the ``high`` default,
    so an unrelated scope entry can never silently downgrade it (section 5).

    Arguments:
        descriptor: The tool being invoked.
        chat: The chat scope's ``confirm`` overrides (tool name to policy). A
            ``None`` value, like an absent key, means inherit the broader scope.
        project: The owning project scope's ``confirm`` overrides.
        global_: The account-wide ``confirm`` overrides.

    Returns:
        True when the call must obtain a recorded human approval before it runs.
    """
    return _confirm_decision(
        descriptor.name,
        high_risk=descriptor.risk == "high",
        chat=chat,
        project=project,
        global_=global_,
    )


def requires_confirmation_spec(
    spec: ToolSpec,
    *,
    chat: dict[str, ConfirmPolicy | None] | None = None,
    project: dict[str, ConfirmPolicy | None] | None = None,
    global_: dict[str, ConfirmPolicy | None] | None = None,
) -> bool:
    """Resolve the consent decision from a runtime ``ToolSpec`` (section 5).

    The dispatch loop holds a :class:`~orchestrator.model.types.ToolSpec`, not a
    :class:`ToolDescriptor`, so it calls this thin wrapper rather than re-encoding
    the rule inline. It shares the one decision core with
    :func:`requires_confirmation`, mapping the runtime ``high`` risk tier onto the
    same tier default so dispatch and prompt-side confirmation never diverge.

    Arguments:
        spec: The resolved runtime spec for the called tool.
        chat: The chat scope's ``confirm`` overrides (tool name to policy).
        project: The owning project scope's ``confirm`` overrides.
        global_: The account-wide ``confirm`` overrides.

    Returns:
        True when the call must obtain a recorded human approval before it runs.
    """
    return _confirm_decision(
        spec.name,
        high_risk=spec.risk == "high",
        chat=chat,
        project=project,
        global_=global_,
    )
