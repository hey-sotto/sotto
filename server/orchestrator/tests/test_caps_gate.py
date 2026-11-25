# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Tests for gating tool exposure on the phone's live ``caps.report`` (tools.md 2.1, 4.3).

A policy-enabled phone tool whose capability the turn's phone has not granted drops
from the callable tier to the catalog tier, marked as needing a permission. A phone
with no report yet keeps today's policy-only exposure (the dispatch-time backstop
covers it). No model, sidecar or network is involved.
"""

from __future__ import annotations

import asyncio
import json

import pytest

from orchestrator import main
from orchestrator.agent import PromptAssembler
from orchestrator.model.types import TurnContext
from orchestrator.store import InMemoryChatStore
from orchestrator.tools_channel import SidecarControlChannel
from orchestrator.turn_tools import apply_turn_tools

_PEER_A = "a1" * 32
_PEER_B = "b2" * 32

type Report = tuple[set[str], bool] | None


class _Stream:
    """A minimal control stream: only what attaching and reading a report needs."""

    def __init__(self, peer: str) -> None:
        self._peer = peer
        self.inbound: asyncio.Queue[bytes | None] = asyncio.Queue()

    @property
    def peer_node_id(self) -> str:
        return self._peer

    async def send_frame(self, payload: bytes) -> None:
        return None

    async def recv_frame(self) -> bytes | None:
        return await self.inbound.get()

    async def aclose(self) -> None:
        self.inbound.put_nowait(None)

    def report(self, granted: list[str], shizuku: bool = False) -> None:
        body = {"type": "caps.report", "granted": granted, "shizuku": shizuku}
        self.inbound.put_nowait(json.dumps(body).encode())


class _Attacher:
    def __init__(self, *streams: _Stream) -> None:
        self.items: asyncio.Queue[_Stream] = asyncio.Queue()
        for stream in streams:
            self.items.put_nowait(stream)

    async def __call__(self) -> _Stream:
        return await self.items.get()


async def _channel(*streams: _Stream) -> SidecarControlChannel:
    channel = SidecarControlChannel(_Attacher(*streams))  # type: ignore[arg-type]
    await channel.start()
    for _ in range(200):
        if len(channel.peers) == len(streams):
            return channel
        await asyncio.sleep(0.01)
    pytest.fail("streams never attached")


async def _until(condition: object, what: str) -> None:
    for _ in range(200):
        if condition():  # type: ignore[operator]
            return
        await asyncio.sleep(0.01)
    pytest.fail(f"timed out waiting for {what}")


def _ctx() -> TurnContext:
    return TurnContext(
        chat_id=None, project_id=None, history=[], enabled_tools=[], disabled_tools=[]
    )


def _store() -> InMemoryChatStore:
    store = InMemoryChatStore()
    for name in ("send_sms", "set_timer", "get_battery", "web_search"):
        store.set_tool_policy(name, "global", None, True)
    return store


def _apply(
    store: InMemoryChatStore,
    lookup: object = None,
    *,
    peer: str | None = None,
    dispatch: bool = True,
) -> TurnContext:
    ctx = _ctx()
    apply_turn_tools(
        ctx,
        store,
        project_id=None,
        chat_id=None,
        peer_id=peer,
        web_search_configured=True,
        dispatch_enabled=dispatch,
        caps_lookup=lookup,  # type: ignore[arg-type]
    )
    return ctx


def _callable(ctx: TurnContext) -> set[str]:
    return {t.name for t in ctx.enabled_tools}


def _fixed(report: Report):
    return lambda peer_id: report


def test_no_lookup_is_policy_only() -> None:
    ctx = _apply(_store())
    assert {"send_sms", "set_timer", "web_search"} <= _callable(ctx)
    assert ctx.permission_needed == frozenset()


def test_no_report_yet_is_policy_only() -> None:
    ctx = _apply(_store(), _fixed(None), peer=_PEER_A)
    assert {"send_sms", "set_timer", "get_battery"} <= _callable(ctx)
    assert ctx.permission_needed == frozenset()


def test_report_granting_sms_keeps_send_sms_callable() -> None:
    ctx = _apply(_store(), _fixed(({"sms", "alarms", "device_status"}, False)), peer=_PEER_A)
    assert {"send_sms", "set_timer", "get_battery"} <= _callable(ctx)
    assert ctx.permission_needed == frozenset()


def test_report_without_sms_moves_send_sms_to_the_catalog_marked_permission_needed() -> None:
    ctx = _apply(_store(), _fixed(({"alarms", "device_status"}, False)), peer=_PEER_A)
    assert "send_sms" not in _callable(ctx)
    assert "send_sms" in {t.name for t in ctx.disabled_tools}
    assert ctx.permission_needed == frozenset({"send_sms"})
    assert {"set_timer", "get_battery", "web_search"} <= _callable(ctx)
    system, _ = PromptAssembler().build_system(ctx)
    assert "send_sms" in system.content
    assert "permission needed" in system.content


def test_a_report_of_nothing_hides_every_enabled_phone_tool_but_not_mac_tools() -> None:
    ctx = _apply(_store(), _fixed((set(), False)), peer=_PEER_A)
    assert _callable(ctx) == {"web_search"}
    assert ctx.permission_needed == frozenset({"send_sms", "set_timer", "get_battery"})


def test_a_policy_disabled_tool_is_not_marked_permission_needed() -> None:
    store = InMemoryChatStore()
    ctx = _apply(store, _fixed((set(), False)), peer=_PEER_A)
    assert ctx.permission_needed == frozenset()


def test_dispatch_off_is_unchanged() -> None:
    ctx = _apply(_store(), _fixed((set(), False)), peer=_PEER_A, dispatch=False)
    assert ctx.enabled_tools == []
    assert ctx.permission_needed == frozenset()


def test_lookup_receives_the_turns_peer() -> None:
    seen: list[str | None] = []

    def lookup(peer_id: str | None) -> Report:
        seen.append(peer_id)
        return None

    _apply(_store(), lookup, peer=_PEER_A)
    assert seen == [_PEER_A]


async def test_channel_caps_report_distinguishes_no_report_from_reported_nothing() -> None:
    a = _Stream(_PEER_A)
    channel = await _channel(a)
    try:
        assert channel.caps_report(_PEER_A) is None
        assert channel.caps_report() is None
        a.report([])
        await _until(lambda: channel.caps_report(_PEER_A) is not None, "report")
        assert channel.caps_report(_PEER_A) == (set(), False)
        assert channel.caps_report() == (set(), False)
        assert channel.caps_report("unknown") is None
    finally:
        await channel.aclose()


async def test_two_phones_the_turns_own_peer_decides() -> None:
    a, b = _Stream(_PEER_A), _Stream(_PEER_B)
    channel = await _channel(a, b)
    try:
        a.report(["sms"])
        b.report(["alarms"])
        await _until(
            lambda: channel.caps_report(_PEER_A) and channel.caps_report(_PEER_B), "reports"
        )
        ctx_a = _apply(_store(), channel.caps_report, peer=_PEER_A)
        ctx_b = _apply(_store(), channel.caps_report, peer=_PEER_B)
        assert "send_sms" in _callable(ctx_a)
        assert "send_sms" not in _callable(ctx_b)
        assert "set_timer" not in _callable(ctx_a)
        assert "set_timer" in _callable(ctx_b)
        # No peer id with several phones attached: policy-only.
        ctx_none = _apply(_store(), channel.caps_report, peer=None)
        assert {"send_sms", "set_timer"} <= _callable(ctx_none)
    finally:
        await channel.aclose()


async def test_no_peer_id_with_one_phone_uses_that_phones_report() -> None:
    a = _Stream(_PEER_A)
    channel = await _channel(a)
    try:
        a.report(["alarms"])
        await _until(lambda: channel.caps_report() is not None, "report")
        ctx = _apply(_store(), channel.caps_report, peer=None)
        assert "send_sms" not in _callable(ctx)
        assert "set_timer" in _callable(ctx)
    finally:
        await channel.aclose()


async def test_a_revoked_grant_moves_the_tool_to_the_catalog_next_turn() -> None:
    a = _Stream(_PEER_A)
    channel = await _channel(a)
    try:
        a.report(["sms"])
        await _until(lambda: channel.caps_report(_PEER_A) is not None, "first report")
        before = _apply(_store(), channel.caps_report, peer=_PEER_A)
        assert "send_sms" in _callable(before)
        a.report([])
        await _until(lambda: channel.caps_report(_PEER_A) == (set(), False), "revoking report")
        after = _apply(_store(), channel.caps_report, peer=_PEER_A)
        assert "send_sms" not in _callable(after)
        assert "send_sms" in after.permission_needed
        # The running turn's context is not touched by the later report.
        assert "send_sms" in _callable(before)
    finally:
        await channel.aclose()


async def test_anchor_and_warm_tool_block_equals_the_turn_with_the_sole_phone_attached(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    a = _Stream(_PEER_A)
    channel = await _channel(a)
    try:
        a.report(["alarms", "device_status"])
        await _until(lambda: channel.caps_report(_PEER_A) is not None, "report")
        store = _store()
        monkeypatch.setattr(main, "store", store)
        monkeypatch.setattr(main, "_default_project_id", None)
        monkeypatch.setattr(main, "_control_channel", lambda: channel)
        monkeypatch.setattr(main, "_tool_dispatcher", object())
        warm = main._anchor_context()
        turn = _ctx()
        turn.now = warm.now
        apply_turn_tools(
            turn,
            main.store,
            project_id=warm.project_id,
            chat_id=None,
            peer_id=_PEER_A,
            web_search_configured=main.load_tools_config().searxng_url is not None,
            dispatch_enabled=True,
            caps_lookup=main._caps_report,
        )
        assembler = PromptAssembler()
        warm_system, warm_tools = assembler.build_system(warm)
        turn_system, turn_tools = assembler.build_system(turn)
        assert warm_system.content == turn_system.content
        assert warm_tools == turn_tools
        assert "send_sms" in warm.permission_needed
    finally:
        await channel.aclose()
