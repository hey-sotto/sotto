# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors

"""The canonical tool interface, the v1 registry, and two-tier exposure.

The orchestrator owns the single source of truth for tools: the **sotto tool
descriptor** (docs/specs/tools.md section 1.1). Every tool is defined once as a
:class:`ToolDescriptor`; both the OpenAI function schema handed to the model
(section 1.3) and the runtime :class:`~orchestrator.model.types.ToolSpec` the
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
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Literal

from orchestrator.activity import DETAIL_MAX, LABEL_MAX, SUMMARY_MAX, clamp
from orchestrator.model.types import (
    ActivityState,
    ConfirmPolicy,
    RiskTier,
    ToolCall,
    ToolExecutor,
    ToolResult,
    ToolSpec,
)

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
    """The sotto tool descriptor: the single source of truth for one tool.

    Defined once in the orchestrator; the OpenAI function schema (section 1.3)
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


# ---------------------------------------------------------------------------
# Activity display functions (tools.md section 1.2)
# ---------------------------------------------------------------------------

_DIGIT_RUN = re.compile(r"\d{3,}")
_CONTACT_FALLBACK = "a contact"
_SUBJECT_MAX = 40
_SEARCH_DETAIL_MAX_RESULTS = 20


@dataclass(frozen=True, slots=True)
class ToolLabels:
    """The display text for one tool call in the activity list.

    Arguments:
        label: A present-tense sentence while running, past tense once settled.
        summary: A short outcome, or None while running.
        detail: An optional longer plain-text body.
    """

    label: str
    summary: str | None = None
    detail: str | None = None


# ``result`` is None while the call is running.
type DisplayFn = Callable[[ToolCall, ToolResult | None], ToolLabels]


def item_state_for(result: ToolResult) -> ActivityState:
    """Map a tool result to the activity item state.

    Arguments:
        result: The settled tool result.

    Returns:
        ``done`` for ``ok``, ``skipped`` for a human-declined call, ``failed`` otherwise.
    """
    if result.status == "ok":
        return "done"
    if result.status == "denied" and result.decision == "denied":
        return "skipped"
    return "failed"


def recipient_phrase(arg: object) -> str:
    """Name a recipient for a label, or ``a contact`` when it could be a number.

    The Mac normally holds only a contact name, but a model can write a number into
    a call argument. Any run of three or more digits is treated as a number.

    Arguments:
        arg: The model-written recipient argument.

    Returns:
        The trimmed argument when it is text with no digit run of 3 or more,
        otherwise ``a contact``.
    """
    if not isinstance(arg, str):
        return _CONTACT_FALLBACK
    text = " ".join(arg.split())
    if not text or _DIGIT_RUN.search(text):
        return _CONTACT_FALLBACK
    return clamp(text, _SUBJECT_MAX) or _CONTACT_FALLBACK


def _safe_text(value: object, fallback: str) -> str:
    """Echo a short argument into a label unless it holds a digit run of 3 or more."""
    if not isinstance(value, str):
        return fallback
    text = " ".join(value.split())
    if not text or _DIGIT_RUN.search(text):
        return fallback
    return clamp(text, _SUBJECT_MAX) or fallback


def _duration_phrase(seconds: object) -> str:
    """Spell a duration in hours, minutes and seconds, never a long digit run."""
    fallback = "the requested time"
    if isinstance(seconds, bool) or not isinstance(seconds, int | float) or seconds <= 0:
        return fallback
    total = int(seconds)
    hours, rest = divmod(total, 3600)
    minutes, secs = divmod(rest, 60)
    if hours >= 100:
        return fallback
    parts = [
        f"{n} {word}{'' if n == 1 else 's'}"
        for n, word in ((hours, "hour"), (minutes, "minute"), (secs, "second"))
        if n
    ]
    return " ".join(parts) or fallback


def _status_summary(result: ToolResult) -> str:
    """Summarize a result that did not run to completion."""
    if result.status == "denied":
        return "Declined" if result.decision == "denied" else "Not allowed"
    if result.status == "unavailable":
        return "Not available"
    if result.status == "timeout":
        return "Timed out"
    return "Failed"


def _templated(
    present: str,
    past: str,
    neutral: str,
    subject: Callable[[ToolCall], str] | None = None,
    ok_summary: str | Callable[[ToolCall], str] | None = None,
) -> DisplayFn:
    """Build a display function from three label templates.

    The templates take one ``{s}`` placeholder filled from call arguments only.
    ``present`` is used while running, ``past`` once ok, ``neutral`` (a bare imperative)
    once settled any other way; ``display_for`` turns that imperative into "Couldn't ..."
    or "Didn't ...".
    """

    def display(call: ToolCall, result: ToolResult | None) -> ToolLabels:
        s = subject(call) if subject else ""
        if result is None:
            return ToolLabels(present.format(s=s))
        if result.status != "ok":
            return ToolLabels(neutral.format(s=s), _status_summary(result))
        summary = ok_summary(call) if callable(ok_summary) else ok_summary
        return ToolLabels(past.format(s=s), summary)

    return display


def _on_off(value: object) -> str:
    if isinstance(value, bool):
        return "on" if value else "off"
    return ""


def _web_search_display(call: ToolCall, result: ToolResult | None) -> ToolLabels:
    """Label a web search; the one display function that reads the tool output."""
    query = " ".join(str(call.arguments.get("query", "")).split()) or "the web"
    if result is None:
        return ToolLabels(f"Searching the web for {query}")
    if result.status != "ok":
        if (result.error or {}).get("code") == "search_blocked":
            return ToolLabels(f"Search the web for {query}", "Search engines did not answer")
        return ToolLabels(f"Search the web for {query}", _status_summary(result))
    raw = (result.output or {}).get("results")
    found = [r for r in raw if isinstance(r, dict)] if isinstance(raw, list) else []
    lines = [
        f"{str(r.get('title') or '').strip()}\n{str(r.get('url') or '').strip()}"
        for r in found[:_SEARCH_DETAIL_MAX_RESULTS]
    ]
    n = len(found)
    return ToolLabels(
        f"Searched the web for {query}",
        f"{n} result{'' if n == 1 else 's'}",
        "\n\n".join(lines) or None,
    )


def _knowledge_search_display(call: ToolCall, result: ToolResult | None) -> ToolLabels:
    query = " ".join(str(call.arguments.get("query", "")).split()) or "your documents"
    return _templated(
        f"Searching your documents for {query}",
        f"Searched your documents for {query}",
        f"Search your documents for {query}",
    )(call, result)


def _args(call: ToolCall, key: str) -> object:
    return call.arguments.get(key)


# Phone tools: every function here reads call.arguments and ToolResult.status only,
# never result.output, and echoes an argument only through the digit-guarded helpers.
TOOL_DISPLAY: dict[str, DisplayFn] = {
    "send_sms": _templated(
        "Sending a text to {s}",
        "Sent a text to {s}",
        "Send a text to {s}",
        lambda c: recipient_phrase(_args(c, "to")),
        "Sent",
    ),
    "place_call": _templated(
        "Calling {s}",
        "Called {s}",
        "Call {s}",
        lambda c: recipient_phrase(_args(c, "to")),
        "Call started",
    ),
    "set_timer": _templated(
        "Setting a timer for {s}",
        "Set a timer for {s}",
        "Set a timer for {s}",
        lambda c: _duration_phrase(_args(c, "duration_seconds")),
        lambda c: f"Timer set for {_duration_phrase(_args(c, 'duration_seconds'))}",
    ),
    "set_alarm": _templated(
        "Setting an alarm for {s}",
        "Set an alarm for {s}",
        "Set an alarm for {s}",
        lambda c: _safe_text(_args(c, "time"), "the requested time"),
        lambda c: f"Alarm set for {_safe_text(_args(c, 'time'), 'the requested time')}",
    ),
    "read_notifications": _templated(
        "Reading your notifications", "Read your notifications", "Read your notifications"
    ),
    "calendar_read": _templated(
        "Reading your calendar", "Read your calendar", "Read your calendar"
    ),
    "calendar_write": _templated(
        "Adding {s} to your calendar",
        "Added {s} to your calendar",
        "Add {s} to your calendar",
        lambda c: _safe_text(_args(c, "title"), "an event"),
    ),
    "open_app": _templated(
        "Opening {s}",
        "Opened {s}",
        "Open {s}",
        lambda c: _safe_text(_args(c, "app"), "an app"),
    ),
    "start_navigation": _templated(
        "Starting navigation to {s}",
        "Started navigation to {s}",
        "Start navigation to {s}",
        lambda c: _safe_text(_args(c, "destination"), "your destination"),
    ),
    "share_content": _templated(
        "Opening the share sheet", "Opened the share sheet", "Open the share sheet"
    ),
    "read_clipboard": _templated(
        "Reading the clipboard", "Read the clipboard", "Read the clipboard"
    ),
    "write_clipboard": _templated(
        "Copying to the clipboard", "Copied to the clipboard", "Copy to the clipboard"
    ),
    "get_battery": _templated("Checking the battery", "Checked the battery", "Check the battery"),
    "media_control": _templated(
        "Controlling media ({s})",
        "Controlled media ({s})",
        "Control media ({s})",
        lambda c: _safe_text(_args(c, "action"), "playback"),
    ),
    "toggle_flashlight": _templated(
        "Turning the flashlight {s}",
        "Turned the flashlight {s}",
        "Turn the flashlight {s}",
        lambda c: _on_off(_args(c, "on")) or "on or off",
    ),
    "toggle_setting": _templated(
        "Turning {s}",
        "Turned {s}",
        "Turn {s}",
        lambda c: " ".join(
            [_safe_text(_args(c, "setting"), "a setting"), _on_off(_args(c, "enabled"))]
        ).strip(),
    ),
    "app_control": _templated(
        "Controlling {s}",
        "Controlled {s}",
        "Control {s}",
        lambda c: _safe_text(_args(c, "app"), "an app"),
    ),
    "set_location_mode": _templated(
        "Setting location mode to {s}",
        "Set location mode to {s}",
        "Set location mode to {s}",
        lambda c: _safe_text(_args(c, "mode"), "a new mode"),
    ),
    # Mac tools.
    "web_search": _web_search_display,
    "knowledge_search": _knowledge_search_display,
}


def _generic_display(call: ToolCall, result: ToolResult | None) -> ToolLabels:
    """The fallback label for a tool with no display function."""
    name = call.name
    if result is None:
        return ToolLabels(f"Using `{name}`")
    if result.status != "ok":
        return ToolLabels(f"Use `{name}`", _status_summary(result))
    return ToolLabels(f"Used `{name}`")


def _outcome_label(imperative: str, result: ToolResult) -> str:
    """Say plainly that a step did not happen: "Couldn't ..." or, if declined, "Didn't ..."."""
    lead = "Didn't" if item_state_for(result) == "skipped" else "Couldn't"
    return f"{lead} {imperative[:1].lower()}{imperative[1:]}"


def display_for(call: ToolCall, result: ToolResult | None) -> ToolLabels:
    """Build the bounded display text for a tool call.

    A step that did not succeed reads "Couldn't <imperative>", or "Didn't <imperative>" when
    the user declined it; the display functions return the bare imperative for those.
    Falls back to a generic label for an unknown tool or a display function that
    raises on malformed arguments, so a model-written argument can never break a turn.

    Arguments:
        call: The tool call.
        result: Its settled result, or None while it is running.

    Returns:
        Labels with the label at most 80 characters, the summary at most 80 and
        the detail at most 4000.
    """
    fn = TOOL_DISPLAY.get(call.name, _generic_display)
    try:
        labels = fn(call, result)
    except Exception:
        labels = _generic_display(call, result)
    if result is not None and result.status != "ok":
        labels = ToolLabels(_outcome_label(labels.label, result), labels.summary, labels.detail)
    return ToolLabels(
        label=clamp(labels.label, LABEL_MAX) or "",
        summary=clamp(labels.summary, SUMMARY_MAX),
        detail=clamp(labels.detail, DETAIL_MAX),
    )


def to_openai_function(descriptor: ToolDescriptor) -> dict[str, Any]:
    """Derive the OpenAI function-calling tool object for an enabled tool.

    Produces exactly the tools.md section 1.3 shape: the descriptor-only metadata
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


# The only capability keys a phone may report as ``requestable`` (tools.md 4.3). The Mac
# ignores any other key, so ``sms`` (role-only, never requestable) cannot become callable.
REQUESTABLE_CAPABILITIES: frozenset[str] = frozenset({"phone_call"})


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
        """Derive one OpenAI function object per callable tool (section 1.3)."""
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
            "# The user must enable these in the sotto app (Tools screen)."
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


NO_SEARCH_BACKEND = "no_search_backend"
"""The ``unavailable_reason`` code for ``web_search`` while no backend is configured."""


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


def unavailable_reason(descriptor: ToolDescriptor, *, web_search_configured: bool) -> str | None:
    """Why this Mac cannot run a tool, as a short machine code.

    Derived from ``is_withheld`` so the rule stays in one place.

    Arguments:
        descriptor: The registry descriptor to test.
        web_search_configured: Whether a web search backend is configured.

    Returns:
        ``NO_SEARCH_BACKEND`` when the tool is withheld, otherwise None.
    """
    if is_withheld(descriptor, web_search_configured=web_search_configured):
        return NO_SEARCH_BACKEND
    return None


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
