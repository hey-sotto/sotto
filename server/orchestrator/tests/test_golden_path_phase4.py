# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Phase 4 golden-path end-to-end test (testing.md section 8).

This is the single automated test that proves the Phase 4 tool and permission
machinery is real: the agent loop invokes a permitted low-risk tool whose result
feeds back into the reply, and it gates a high-risk tool on human consent,
denying it without consent and running it after consent, with every invocation
and permission grant landing in the append-only audit trail.

Everything real from the phase-4 slices participates: the canonical tool registry
and two-tier exposure (``tools.resolve_exposure``), the risk-tier confirmation
rule (``tools.requires_confirmation``), the multi-step dispatch loop in
``agent.run_agent_turn``, and the audit trail (``audit.InMemoryAuditLog``). Only
the two external boundaries are faked, exactly as testing.md section 1 requires:
the model is a deterministic ``ScriptedModelClient`` and the phone is a fake
``ToolDispatcher`` that returns canned results and consent decisions. No model,
no GPU, no network, and no real device action, so the whole flow is ``test:ci``
and a runner can close on it (testing.md section 2).
"""

from __future__ import annotations

import json
from pathlib import Path

from orchestrator.agent import run_agent_turn_buffered
from orchestrator.audit import InMemoryAuditLog, PermissionGrant
from orchestrator.model.router import ModelRouter
from orchestrator.model.testing import ScriptedModelClient, ScriptedStep
from orchestrator.model.types import (
    ModelMessage,
    ToolCall,
    ToolResult,
    ToolSpec,
    TurnContext,
)
from orchestrator.tools import requires_confirmation, resolve_exposure, to_spec

# The phone reports these capabilities granted (tools.md section 4.3): the SMS
# permission is held, so send_sms is callable once policy-enabled.
GRANTED_CAPS = {"sms"}
# The account enables one Mac-side low-risk tool and one phone high-risk tool.
# Everything else in the registry stays off by default (design section 12).
POLICY = {"web_search": True, "send_sms": True}


class FakePhoneDispatcher:
    """A ToolDispatcher standing in for the phone across the iroh control stream.

    A Mac-side (server) tool returns a canned result inline. A phone-side (client)
    tool honors ``consent``: when confirmation is required and consent is denied,
    it returns a ``denied`` result, otherwise it runs and reports ``ok``. This is
    the tools.md section 3 round-trip with the human decision faked.
    """

    def __init__(self) -> None:
        """Start with consent granted; a test flips it per scenario."""
        self.consent = "approved"
        self.seen: list[tuple[str, bool]] = []

    async def dispatch(
        self, call: ToolCall, spec: ToolSpec, *, requires_confirmation: bool
    ) -> ToolResult:
        """Return the canned result for the tool, gating client tools on consent."""
        self.seen.append((call.name, requires_confirmation))
        if spec.executor == "server":
            return ToolResult(status="ok", output={"results": ["sunny, 24C"]})
        if requires_confirmation and self.consent == "denied":
            return ToolResult(
                status="denied",
                decision="denied",
                error={"code": "user_denied", "message": "User declined to send the SMS."},
            )
        return ToolResult(
            status="ok",
            output={"delivered": True},
            decision="approved" if requires_confirmation else None,
        )


def _router() -> ModelRouter:
    """Build a router with the three tier tags the loop resolves against."""
    return ModelRouter({"fast": "tag-fast", "quality": "tag-quality", "edge": "tag-edge"})


def _turn(
    history: list[ModelMessage], enabled: list[ToolSpec], disabled: list[ToolSpec]
) -> TurnContext:
    """Build a TurnContext carrying the resolved two-tier tool split."""
    return TurnContext(
        chat_id="chat-home",
        project_id="proj-home",
        history=history,
        enabled_tools=enabled,
        disabled_tools=disabled,
    )


async def test_phase4_golden_path() -> None:
    """Permitted low-risk call, high-risk consent gate, and a full audit trail.

    The cohesive phase-4 slice through the real tool machinery:

    1. The phone reports its granted capabilities; the grant is audited.
    2. Two-tier exposure is resolved: web_search and send_sms are callable, and a
       high-risk tool that is off (place_call) is catalog-only, never callable.
    3. A turn calls the low-risk Mac-side web_search; it runs, its result feeds
       back, and the model answers. No confirmation, audited ``ok``.
    4. A turn calls the high-risk send_sms with consent denied; the call is gated,
       returns ``denied``, and is audited ``denied``.
    5. The same call with consent granted runs and is audited ``ok``/``approved``.
    """
    audit = InMemoryAuditLog()
    dispatcher = FakePhoneDispatcher()
    router = _router()

    # 1. The phone's capability handshake is recorded in the audit trail.
    audit.record_grant(
        PermissionGrant(granted=sorted(GRANTED_CAPS), shizuku=False, peer_id="phone-1")
    )

    # 2. Resolve the two-tier exposure from the real registry and policy.
    exposure = resolve_exposure(POLICY, granted=GRANTED_CAPS, shizuku=False)
    callable_names = {d.name for d in exposure.callable}
    assert callable_names == {"web_search", "send_sms"}
    # A high-risk tool that is off never reaches the callable set.
    assert "place_call" in {d.name for d in exposure.catalog}
    assert "place_call" not in callable_names

    # The canonical risk-tier rule agrees with how the loop gates each call: the
    # high-risk send_sms confirms by default, the low-risk web_search never does
    # (tools.md section 5). This is the same rule the dispatch loop applies below.
    by_name = {d.name: d for d in exposure.callable}
    assert requires_confirmation(by_name["send_sms"]) is True
    assert requires_confirmation(by_name["web_search"]) is False

    enabled = exposure.callable_specs()
    disabled = [to_spec(d, enabled=False) for d in exposure.catalog]

    # 3. Low-risk Mac-side tool: runs inline, result feeds back into the reply.
    web_client = ScriptedModelClient(
        [
            ScriptedStep(
                tool_calls=[ToolCall("call_web", "web_search", {"query": "weather today"})],
                finish_reason="tool_calls",
            ),
            ScriptedStep(text="It is sunny and 24 degrees.", finish_reason="stop"),
        ]
    )
    web_reply = await run_agent_turn_buffered(
        _turn([ModelMessage(role="user", content="what's the weather?")], enabled, disabled),
        client=web_client,
        router=router,
        dispatcher=dispatcher,
        audit=audit,
    )
    assert web_reply.text == "It is sunny and 24 degrees."
    fed_back = next(m for m in web_client.calls[1].messages if m.role == "tool")
    assert json.loads(fed_back.content or "") == {"results": ["sunny, 24C"]}
    assert dispatcher.seen[-1] == ("web_search", False)

    # 4. High-risk phone tool, consent denied: the call is blocked.
    dispatcher.consent = "denied"
    deny_client = ScriptedModelClient(
        [
            ScriptedStep(
                tool_calls=[
                    ToolCall("call_sms", "send_sms", {"to": "Mom", "body": "running late"})
                ],
                finish_reason="tool_calls",
            ),
            ScriptedStep(text="Okay, I will not send that text.", finish_reason="stop"),
        ]
    )
    deny_reply = await run_agent_turn_buffered(
        _turn([ModelMessage(role="user", content="text mom I'm late")], enabled, disabled),
        client=deny_client,
        router=router,
        dispatcher=dispatcher,
        audit=audit,
    )
    assert deny_reply.text == "Okay, I will not send that text."
    assert dispatcher.seen[-1] == ("send_sms", True)
    denied_msg = next(m for m in deny_client.calls[1].messages if m.role == "tool")
    assert json.loads(denied_msg.content or "")["status"] == "denied"

    # 5. Same high-risk call, consent granted: it runs.
    dispatcher.consent = "approved"
    ok_client = ScriptedModelClient(
        [
            ScriptedStep(
                tool_calls=[
                    ToolCall("call_sms2", "send_sms", {"to": "Mom", "body": "running late"})
                ],
                finish_reason="tool_calls",
            ),
            ScriptedStep(text="Sent.", finish_reason="stop"),
        ]
    )
    ok_reply = await run_agent_turn_buffered(
        _turn([ModelMessage(role="user", content="okay send it")], enabled, disabled),
        client=ok_client,
        router=router,
        dispatcher=dispatcher,
        audit=audit,
    )
    assert ok_reply.text == "Sent."

    # Every invocation and the permission grant are on the audit trail.
    invocations = {r.tool_name + ":" + r.status: r for r in audit.list_invocations().items}
    web = invocations["web_search:ok"]
    assert (web.executor, web.risk, web.requires_confirmation, web.decision) == (
        "mac",
        "low",
        False,
        None,
    )
    denied = invocations["send_sms:denied"]
    assert (denied.executor, denied.risk, denied.requires_confirmation, denied.decision) == (
        "phone",
        "high",
        True,
        "denied",
    )
    assert denied.error_code == "user_denied"
    approved = invocations["send_sms:ok"]
    assert (approved.requires_confirmation, approved.decision) == (True, "approved")

    assert len(audit.list_invocations().items) == 3
    grants = audit.list_grants().items
    assert len(grants) == 1
    assert grants[0].granted == ["sms"]


def test_phase4_golden_path_is_documented() -> None:
    """testing.md documents the Phase 4 golden path and points at this test.

    Acceptance criterion 5: the golden path is written down as the phase-4 slice
    in the testing contract, so the doc and the test cannot drift.
    """
    spec = Path(__file__).resolve().parents[3] / "docs" / "specs" / "testing.md"
    text = spec.read_text(encoding="utf-8")
    assert "### Phase 4" in text
    # Scope the content assertions to the Phase 4 section so they cannot pass on
    # words that merely appear elsewhere in the contract.
    start = text.index("### Phase 4")
    end = text.index("### Phase 5", start)
    section = text[start:end].lower()
    assert "test_golden_path_phase4.py" in section
    # The three pillars of the golden path are named in the section itself.
    assert "consent" in section
    assert "audit" in section
    assert "low-risk" in section
