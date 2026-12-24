# SPDX-License-Identifier: AGPL-3.0-only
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
from collections.abc import AsyncIterator, Callable, Iterator

import httpx
import pytest

from orchestrator import main, models_rest, voice
from orchestrator.agent import PromptAssembler
from orchestrator.audio import get_stt_client, get_tts_client
from orchestrator.main import app, get_model_client
from orchestrator.model.testing import ScriptedModelClient, ScriptedStep
from orchestrator.model.types import TurnContext
from orchestrator.store import InMemoryChatStore, PeerCaps
from orchestrator.stt.testing import ScriptedSttClient
from orchestrator.stt.types import Transcript
from orchestrator.tools_channel import SidecarControlChannel
from orchestrator.tts.testing import ScriptedTtsClient
from orchestrator.turn_tools import apply_turn_tools
from voice_helpers import run_turn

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

    def report(self, granted: list[str], shizuku: bool = False, requestable: object = None) -> None:
        body: dict[str, object] = {"type": "caps.report", "granted": granted, "shizuku": shizuku}
        if requestable is not None:
            body["requestable"] = requestable
        self.inbound.put_nowait(json.dumps(body).encode())


class _Attacher:
    def __init__(self, *streams: _Stream) -> None:
        self.items: asyncio.Queue[_Stream] = asyncio.Queue()
        for stream in streams:
            self.items.put_nowait(stream)

    async def __call__(self) -> _Stream:
        return await self.items.get()


async def _channel(
    *streams: _Stream, on_gated_change: Callable[[], None] | None = None
) -> SidecarControlChannel:
    channel = SidecarControlChannel(
        _Attacher(*streams),  # type: ignore[arg-type]
        on_gated_change=on_gated_change,
    )
    await channel.start()
    for _ in range(200):
        if len(channel.peers) == len({s.peer_node_id for s in streams}):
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


def _store_with_call() -> InMemoryChatStore:
    store = _store()
    store.set_tool_policy("place_call", "global", None, True)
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


def _assert_gate_is_live() -> None:
    """A report without sms must gate send_sms, so a test below cannot pass on a no-op gate."""
    ctx = _apply(_store(), _fixed(({"alarms"}, False)), peer=_PEER_A)
    assert "send_sms" not in _callable(ctx)
    assert ctx.permission_needed == frozenset({"send_sms", "get_battery"})


def test_no_lookup_is_policy_only() -> None:
    _assert_gate_is_live()
    ctx = _apply(_store())
    assert {"send_sms", "set_timer", "web_search"} <= _callable(ctx)
    assert ctx.permission_needed == frozenset()


def test_no_report_yet_is_policy_only() -> None:
    _assert_gate_is_live()
    ctx = _apply(_store(), _fixed(None), peer=_PEER_A)
    assert {"send_sms", "set_timer", "get_battery"} <= _callable(ctx)
    assert ctx.permission_needed == frozenset()


def test_report_granting_sms_keeps_send_sms_callable() -> None:
    _assert_gate_is_live()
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
    _assert_gate_is_live()
    store = InMemoryChatStore()
    ctx = _apply(store, _fixed((set(), False)), peer=_PEER_A)
    assert ctx.permission_needed == frozenset()


def test_dispatch_off_is_unchanged() -> None:
    _assert_gate_is_live()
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


async def test_requestable_capability_stays_callable_and_not_permission_needed() -> None:
    a = _Stream(_PEER_A)
    channel = await _channel(a)
    try:
        a.report(["alarms"], requestable=["phone_call"])
        await _until(lambda: channel.caps_report(_PEER_A) is not None, "report")
        ctx = _apply(_store_with_call(), channel.caps_report, peer=_PEER_A)
        assert "place_call" in _callable(ctx)
        assert "place_call" not in ctx.permission_needed
        # The grant later lands: the phone stops reporting it as requestable.
        a.report(["alarms", "phone_call"])
        await _until(
            lambda: channel.caps_report(_PEER_A) == ({"alarms", "phone_call"}, False), "grant"
        )
        ctx = _apply(_store_with_call(), channel.caps_report, peer=_PEER_A)
        assert "place_call" in _callable(ctx)
    finally:
        await channel.aclose()


async def test_a_non_allowed_requestable_key_is_ignored() -> None:
    a = _Stream(_PEER_A)
    channel = await _channel(a)
    try:
        a.report(["alarms"], requestable=["sms"])
        await _until(lambda: channel.caps_report(_PEER_A) is not None, "report")
        assert channel.caps_report(_PEER_A) == ({"alarms"}, False)
        ctx = _apply(_store_with_call(), channel.caps_report, peer=_PEER_A)
        assert "send_sms" not in _callable(ctx)
        assert "send_sms" in ctx.permission_needed
    finally:
        await channel.aclose()


async def test_requestable_to_granted_does_not_fire_the_gated_change_hook() -> None:
    fired: list[int] = []
    a = _Stream(_PEER_A)
    channel = await _channel(a, on_gated_change=lambda: fired.append(1))
    try:
        a.report(["alarms"], requestable=["phone_call"])
        await _until(lambda: len(fired) == 1, "first gating report")
        a.report(["alarms", "phone_call"])
        await _until(
            lambda: channel.caps_report(_PEER_A) == ({"alarms", "phone_call"}, False), "grant"
        )
        await asyncio.sleep(0.05)
        assert len(fired) == 1
    finally:
        await channel.aclose()


async def test_absent_or_malformed_requestable_changes_nothing() -> None:
    a = _Stream(_PEER_A)
    channel = await _channel(a)
    try:
        a.report([], requestable="sms")
        await _until(lambda: channel.caps_report(_PEER_A) is not None, "report")
        assert channel.caps_report(_PEER_A) == (set(), False)
        ctx = _apply(_store(), channel.caps_report, peer=_PEER_A)
        assert "send_sms" in ctx.permission_needed
        a.report([], requestable=[3, None])
        await asyncio.sleep(0.05)
        assert channel.caps_report(_PEER_A) == (set(), False)
    finally:
        await channel.aclose()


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


# --- Shizuku: the flag gates the Shizuku-backed tools, not membership in granted ---


def _shizuku_store() -> InMemoryChatStore:
    store = InMemoryChatStore()
    store.set_tool_policy("toggle_setting", "global", None, True)
    return store


def test_shizuku_tool_is_hidden_when_only_the_key_is_granted() -> None:
    ctx = _apply(_shizuku_store(), _fixed(({"shizuku"}, False)), peer=_PEER_A)
    assert "toggle_setting" not in _callable(ctx)
    assert ctx.permission_needed == frozenset({"toggle_setting"})


def test_shizuku_tool_is_callable_when_the_flag_is_set() -> None:
    ctx = _apply(_shizuku_store(), _fixed((set(), True)), peer=_PEER_A)
    assert "toggle_setting" in _callable(ctx)
    assert ctx.permission_needed == frozenset()


# --- The rendered catalog block (the real agent.py rendering) ---


def test_permission_needed_tools_render_in_their_own_block_not_as_off() -> None:
    store = _store()
    store.set_tool_policy("set_alarm", "global", None, False)
    ctx = _apply(store, _fixed(({"alarms", "device_status"}, False)), peer=_PEER_A)
    system, _ = PromptAssembler().build_system(ctx)
    text = system.content
    needs = text.split("## Tools that need a permission on the phone")[1].split("\n\n")[0]
    assert "send_sms" in needs
    assert "(permission needed" in needs
    assert "set_alarm" not in needs
    off = text.split("## Tools that exist but are OFF")[1].split("\n\n")[0]
    assert "set_alarm" in off
    assert "send_sms" not in off


# --- A report lasts one connection ---


async def test_a_lost_stream_drops_its_report_so_exposure_is_policy_only_again() -> None:
    a = _Stream(_PEER_A)
    channel = await _channel(a)
    try:
        a.report(["alarms"])
        await _until(lambda: channel.caps_report(_PEER_A) is not None, "report")
        assert "send_sms" not in _callable(_apply(_store(), channel.caps_report, peer=_PEER_A))
        await a.aclose()
        await _until(lambda: channel.caps_report(_PEER_A) is None, "report dropped")
        ctx = _apply(_store(), channel.caps_report, peer=_PEER_A)
        assert "send_sms" in _callable(ctx)
        assert ctx.permission_needed == frozenset()
    finally:
        await channel.aclose()


async def test_a_cleared_peers_later_report_works() -> None:
    a, a2 = _Stream(_PEER_A), _Stream(_PEER_A)
    attacher = _Attacher(a)
    channel = SidecarControlChannel(attacher)  # type: ignore[arg-type]
    await channel.start()
    try:
        await _until(lambda: channel.peers == (_PEER_A,), "attach")
        a.report(["sms"])
        await _until(lambda: channel.caps_report(_PEER_A) is not None, "report")
        await a.aclose()
        await _until(lambda: channel.caps_report(_PEER_A) is None, "report dropped")
        attacher.items.put_nowait(a2)
        await _until(lambda: channel.peers == (_PEER_A,), "reattach")
        a2.report(["alarms"])
        await _until(lambda: channel.caps_report(_PEER_A) is not None, "second report")
        assert channel.caps_report(_PEER_A) == ({"alarms"}, False)
    finally:
        await channel.aclose()


async def test_a_reconnect_replacing_the_stream_keeps_the_report() -> None:
    a, a2 = _Stream(_PEER_A), _Stream(_PEER_A)
    attacher = _Attacher(a)
    channel = SidecarControlChannel(attacher)  # type: ignore[arg-type]
    await channel.start()
    try:
        await _until(lambda: channel.peers == (_PEER_A,), "attach")
        a.report(["sms"])
        await _until(lambda: channel.caps_report(_PEER_A) is not None, "report")
        attacher.items.put_nowait(a2)
        await _until(lambda: channel._streams.get(_PEER_A) is a2, "replacement")
        await _until(lambda: a not in channel._readers, "old retired")
        assert channel.caps_report(_PEER_A) == ({"sms"}, False)
    finally:
        await channel.aclose()


# --- A turn right after a reconnect renders the prompt the warm sent ---


async def test_prompt_report_outlives_a_lost_stream_until_the_next_report() -> None:
    a, a2 = _Stream(_PEER_A), _Stream(_PEER_A)
    attacher = _Attacher(a)
    channel = SidecarControlChannel(attacher)  # type: ignore[arg-type]
    await channel.start()
    try:
        await _until(lambda: channel.peers == (_PEER_A,), "attach")
        assert channel.prompt_caps_report(_PEER_A) is None
        a.report(["alarms"])
        await _until(lambda: channel.caps_report(_PEER_A) is not None, "report")
        await a.aclose()
        await _until(lambda: channel.caps_report(_PEER_A) is None, "report dropped")
        # The dispatch-time view is strict, the prompt view remembers the last report.
        assert channel.prompt_caps_report(_PEER_A) == ({"alarms"}, False)
        attacher.items.put_nowait(a2)
        await _until(lambda: channel.peers == (_PEER_A,), "reattach")
        assert channel.caps_report() is None
        assert channel.prompt_caps_report() == ({"alarms"}, False)
        a2.report(["alarms", "contacts"])
        await _until(lambda: channel.caps_report(_PEER_A) is not None, "second report")
        assert channel.prompt_caps_report(_PEER_A) == ({"alarms", "contacts"}, False)
    finally:
        await channel.aclose()


async def test_the_first_turn_after_a_reconnect_renders_the_warmed_tool_block(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    a, a2 = _Stream(_PEER_A), _Stream(_PEER_A)
    attacher = _Attacher(a)
    channel = SidecarControlChannel(attacher)  # type: ignore[arg-type]
    await channel.start()
    try:
        await _until(lambda: channel.peers == (_PEER_A,), "attach")
        a.report(["alarms", "device_status"])
        await _until(lambda: channel.caps_report(_PEER_A) is not None, "report")
        monkeypatch.setattr(main, "store", _store())
        monkeypatch.setattr(main, "_default_project_id", None)
        monkeypatch.setattr(main, "_control_channel", lambda: channel)
        monkeypatch.setattr(main, "_tool_dispatcher", object())
        monkeypatch.setattr(main, "selected_model", lambda: "model-x")
        warm = main._anchor_context()
        warmed = main._warm_key_for(warm)
        await a.aclose()
        await _until(lambda: channel.caps_report(_PEER_A) is None, "report dropped")
        attacher.items.put_nowait(a2)
        await _until(lambda: channel.peers == (_PEER_A,), "reattach")
        # The popup turn lands before the phone's new report: same prompt as the warm.
        turn = _ctx()
        turn.now = warm.now
        turn.project_instructions = warm.project_instructions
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
        assert "send_sms" in turn.permission_needed
        assert main._warm_key_for(turn) == warmed
    finally:
        await channel.aclose()


# --- Re-anchoring when a report changes the gated set ---


async def test_gated_set_change_for_the_sole_phone_fires_the_hook_once_per_change() -> None:
    fired: list[int] = []
    a = _Stream(_PEER_A)
    channel = await _channel(a, on_gated_change=lambda: fired.append(1))
    try:
        a.report(["alarms"])
        await _until(lambda: len(fired) == 1, "first gating report")
        a.report(["alarms"])
        a.report(["alarms", "contacts"])
        a.report(["sms", "alarms", "device_status"])
        await _until(lambda: len(fired) == 2, "report that lifts the gate")
        await asyncio.sleep(0.05)
        assert len(fired) == 2
    finally:
        await channel.aclose()


async def test_a_dropped_sole_phone_keeps_its_prompt_block_so_nothing_is_re_anchored() -> None:
    fired: list[int] = []
    a = _Stream(_PEER_A)
    channel = await _channel(a, on_gated_change=lambda: fired.append(1))
    try:
        a.report(["alarms"])
        await _until(lambda: len(fired) == 1, "gating report")
        await a.aclose()
        await _until(lambda: channel.peers == (), "drop")
        await asyncio.sleep(0.05)
        # The prompt view still names the last report, so the warmed block is unchanged.
        assert channel.prompt_caps_report() == ({"alarms"}, False)
        assert len(fired) == 1
    finally:
        await channel.aclose()


async def test_gated_set_change_does_not_fire_with_two_phones_attached() -> None:
    fired: list[int] = []
    a, b = _Stream(_PEER_A), _Stream(_PEER_B)
    channel = await _channel(a, b, on_gated_change=lambda: fired.append(1))
    try:
        a.report(["alarms"])
        await _until(lambda: channel.caps_report(_PEER_A) is not None, "report")
        await asyncio.sleep(0.05)
        assert fired == []
    finally:
        await channel.aclose()


class _Jobs:
    def __init__(self) -> None:
        self.calls: list[tuple[str, object]] = []

    def __call__(self, key: str, job: object, **_kwargs: object) -> None:
        self.calls.append((key, job))


class _Scheduler:
    def __init__(self) -> None:
        self.calls: list[tuple[str, object, object]] = []

    def __call__(self, model: str, client: object, anchor: object) -> None:
        self.calls.append((model, client, anchor))


def test_reanchor_for_caps_schedules_the_anchor_on_the_model_in_use(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    scheduler, jobs = _Scheduler(), _Jobs()
    client = object()
    monkeypatch.setattr(models_rest, "schedule_anchor", scheduler)
    monkeypatch.setattr(main.background_work, "submit", jobs)
    monkeypatch.setattr(main, "_last_anchor", (client, "tag"))
    monkeypatch.setattr(main, "selected_model", lambda: "tag")
    monkeypatch.setattr(main, "_store_locked", lambda: False)
    main._run_caps_reanchor()
    # A live turn must be able to cancel it: a queued job, never a scheduled anchor.
    assert scheduler.calls == []
    assert [key for key, _job in jobs.calls] == [main.CAPS_REANCHOR_KEY]


@pytest.mark.parametrize("state", ["never_anchored", "model_switched", "locked"])
def test_reanchor_for_caps_stays_quiet_when_no_anchor_applies(
    monkeypatch: pytest.MonkeyPatch, state: str
) -> None:
    scheduler = _Scheduler()
    monkeypatch.setattr(models_rest, "schedule_anchor", scheduler)
    jobs = _Jobs()
    monkeypatch.setattr(main.background_work, "submit", jobs)
    monkeypatch.setattr(
        main, "_last_anchor", None if state == "never_anchored" else (object(), "t")
    )
    monkeypatch.setattr(
        main, "selected_model", lambda: "other" if state == "model_switched" else "t"
    )
    monkeypatch.setattr(main, "_store_locked", lambda: state == "locked")
    main._run_caps_reanchor()
    assert scheduler.calls == []
    assert jobs.calls == []


async def test_anchor_prompt_cache_remembers_what_it_anchored(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class _Streamer:
        async def stream(self) -> None:  # presence is what the anchor checks
            return None

    async def fake_send(*_a: object, **_k: object) -> None:
        return None

    client = _Streamer()
    monkeypatch.setattr(main, "_last_anchor", None)
    monkeypatch.setattr(main, "selected_model", lambda: "tag")
    monkeypatch.setattr(main, "_store_locked", lambda: False)
    monkeypatch.setattr(main, "send_prompt_anchor", fake_send)
    await main.anchor_prompt_cache(client, "tag")
    assert main._last_anchor == (client, "tag")


# --- The real routes call the gate (production wiring) ---


class _Dispatcher:
    """Truthy stand-in for a tool dispatcher; the model never calls a tool here."""


@pytest.fixture
async def http() -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as ac:
        yield ac


@pytest.fixture
def wired(monkeypatch: pytest.MonkeyPatch) -> Iterator[InMemoryChatStore]:
    store = _store()
    monkeypatch.setattr(main, "store", store)
    monkeypatch.setattr(main, "_default_project_id", None)
    monkeypatch.setattr(main, "_tool_dispatcher", _Dispatcher())
    yield store


def _expected_block(
    monkeypatch: pytest.MonkeyPatch, channel: SidecarControlChannel
) -> tuple[str, list]:
    """The anchored/warmed system message and tools, with ``channel`` the sole phone."""
    monkeypatch.setattr(main, "_control_channel", lambda: channel)
    system, tools = PromptAssembler().build_system(main._anchor_context())
    return system.content, tools


async def test_a_text_turn_is_gated_and_matches_the_anchored_block(
    http: httpx.AsyncClient, wired: InMemoryChatStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    a = _Stream(_PEER_A)
    channel = await _channel(a)
    try:
        a.report(["alarms", "device_status"])
        await _until(lambda: channel.caps_report(_PEER_A) is not None, "report")
        anchored_system, anchored_tools = _expected_block(monkeypatch, channel)
        assert "send_sms" not in {t.name for t in anchored_tools}
        scripted = ScriptedModelClient(matcher=lambda _r: ScriptedStep(text="ok"))
        app.dependency_overrides[get_model_client] = lambda: scripted
        try:
            response = await http.post(
                "/v1/chat/completions",
                headers={"X-Sotto-Peer": _PEER_A},
                json={"model": "sotto", "messages": [{"role": "user", "content": "hi"}]},
            )
        finally:
            app.dependency_overrides.pop(get_model_client, None)
        assert response.status_code == 200
        request = scripted.calls[0]
        assert "send_sms" not in {t.name for t in request.tools}
        assert {"set_timer", "get_battery"} <= {t.name for t in request.tools}
        assert request.tools == anchored_tools
        assert request.messages[0].content == anchored_system
    finally:
        await channel.aclose()


async def test_a_voice_turn_is_gated_and_matches_the_anchored_block(
    http: httpx.AsyncClient, wired: InMemoryChatStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    a = _Stream(_PEER_A)
    channel = await _channel(a)
    stt = ScriptedSttClient(
        [Transcript(text="set a timer", duration=1.0, model="parakeet-tdt-0.6b-v2")]
    )
    tts = ScriptedTtsClient([b"OpusHead", b"OpusTags", b"audio"])
    model = ScriptedModelClient(matcher=lambda _r: ScriptedStep(text="Done."))
    app.dependency_overrides[get_stt_client] = lambda: stt
    app.dependency_overrides[get_tts_client] = lambda: tts
    app.dependency_overrides[voice.get_model_client] = lambda: model
    try:
        a.report(["alarms", "device_status"])
        await _until(lambda: channel.caps_report(_PEER_A) is not None, "report")
        anchored_system, anchored_tools = _expected_block(monkeypatch, channel)
        post, _audio, _events = await run_turn(
            http, "caps-voice-turn", extra_headers={"X-Sotto-Peer": _PEER_A}
        )
        assert post.status_code == 200
        request = model.calls[0]
        assert "send_sms" not in {t.name for t in request.tools}
        assert request.tools == anchored_tools
        assert request.messages[0].content == anchored_system
    finally:
        app.dependency_overrides.pop(get_stt_client, None)
        app.dependency_overrides.pop(get_tts_client, None)
        app.dependency_overrides.pop(voice.get_model_client, None)
        await channel.aclose()


# --- Round 2 ---


class _Timer:
    def __init__(self, delay: float, callback: Callable[[], None]) -> None:
        self.delay = delay
        self.callback = callback
        self.cancelled = False

    def cancel(self) -> None:
        self.cancelled = True


class _Timers:
    """A fake clock: ``main._call_later`` records timers and a test fires them."""

    def __init__(self) -> None:
        self.timers: list[_Timer] = []

    def __call__(self, delay: float, callback: Callable[[], None]) -> _Timer:
        timer = _Timer(delay, callback)
        self.timers.append(timer)
        return timer

    def live(self) -> list[_Timer]:
        return [t for t in self.timers if not t.cancelled]


def test_flapping_reports_debounce_to_one_settled_reanchor(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    timers, jobs = _Timers(), _Jobs()
    client = object()
    monkeypatch.setattr(main, "_call_later", timers)
    monkeypatch.setattr(main.background_work, "submit", jobs)
    monkeypatch.setattr(main, "_last_anchor", (client, "tag"))
    monkeypatch.setattr(main, "selected_model", lambda: "tag")
    monkeypatch.setattr(main, "_store_locked", lambda: False)
    for _ in range(3):
        main._reanchor_for_caps()
    assert jobs.calls == []
    (pending,) = timers.live()
    assert pending.delay == main._CAPS_SETTLE_S
    pending.callback()
    assert [key for key, _job in jobs.calls] == [main.CAPS_REANCHOR_KEY]


def test_a_reanchor_owed_while_locked_runs_after_unlock(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    scheduler = _Scheduler()
    client = object()
    locked = {"on": True}
    monkeypatch.setattr(models_rest, "schedule_anchor", scheduler)
    monkeypatch.setattr(main, "_last_anchor", (client, "tag"))
    monkeypatch.setattr(main, "_anchor_after_unlock", None)
    monkeypatch.setattr(main, "selected_model", lambda: "tag")
    monkeypatch.setattr(main, "_store_locked", lambda: locked["on"])
    main._run_caps_reanchor()
    assert scheduler.calls == []
    locked["on"] = False
    main._anchor_once_unlocked()
    assert scheduler.calls == [("tag", client, main.anchor_prompt_cache)]


async def test_a_report_on_a_replaced_stream_is_ignored() -> None:
    a = _Stream(_PEER_A)
    channel = await _channel(a)
    try:
        stale = _Stream(_PEER_A)
        channel._handle_message(
            {"type": "caps.report", "granted": ["sms"], "shizuku": False}, stale
        )  # type: ignore[arg-type]
        assert channel.caps_report(_PEER_A) is None
        channel._handle_message({"type": "caps.report", "granted": ["sms"], "shizuku": False}, a)  # type: ignore[arg-type]
        assert channel.caps_report(_PEER_A) == ({"sms"}, False)
    finally:
        await channel.aclose()


async def test_a_late_report_on_an_adopted_then_replaced_stream_is_ignored() -> None:
    old, new = _Stream(_PEER_A), _Stream(_PEER_A)
    attacher = _Attacher(old)
    channel = SidecarControlChannel(attacher)  # type: ignore[arg-type]
    await channel.start()
    try:
        await _until(lambda: channel._streams.get(_PEER_A) is old, "first stream adopted")
        attacher.items.put_nowait(new)
        await _until(lambda: channel._streams.get(_PEER_A) is new, "reconnect replaced it")
        late = {"type": "caps.report", "granted": ["sms"], "shizuku": False}
        channel._handle_message(late, old)  # type: ignore[arg-type]
        assert channel.caps_report(_PEER_A) is None
        new.report(["alarms"])
        await _until(lambda: channel.caps_report(_PEER_A) is not None, "report on the new stream")
        assert channel.caps_report(_PEER_A) == ({"alarms"}, False)
        channel._handle_message(late, old)  # type: ignore[arg-type]
        assert channel.caps_report(_PEER_A) == ({"alarms"}, False)
    finally:
        await channel.aclose()


async def test_closing_the_channel_does_not_fire_the_hook() -> None:
    fired: list[int] = []
    a = _Stream(_PEER_A)
    channel = await _channel(a, on_gated_change=lambda: fired.append(1))
    a.report(["alarms"])
    await _until(lambda: len(fired) == 1, "gating report")
    await channel.aclose()
    assert fired == [1]


async def test_a_second_phone_attaching_fires_the_hook_for_the_lost_sole_phone() -> None:
    fired: list[int] = []
    a, b = _Stream(_PEER_A), _Stream(_PEER_B)
    attacher = _Attacher(a)
    channel = SidecarControlChannel(attacher, on_gated_change=lambda: fired.append(1))  # type: ignore[arg-type]
    await channel.start()
    try:
        await _until(lambda: channel.peers == (_PEER_A,), "first phone")
        a.report(["alarms"])
        await _until(lambda: len(fired) == 1, "gating report")
        attacher.items.put_nowait(b)
        await _until(lambda: len(channel.peers) == 2, "second phone")
        assert len(fired) == 2
        await b.aclose()
        await _until(lambda: channel.peers == (_PEER_A,), "second phone gone")
        assert len(fired) == 3
    finally:
        await channel.aclose()


def test_isolation_a_leaves_the_anchor_state_set() -> None:
    main._last_anchor = (object(), "leaked")
    main._anchor_after_unlock = (object(), "leaked")


def test_isolation_b_starts_with_none() -> None:
    assert main._last_anchor is None
    assert main._anchor_after_unlock is None
    assert main._caps_reanchor_timer is None


class _Recorder:
    """A model client that records the system message of every request it streams."""

    def __init__(self) -> None:
        self.systems: list[str] = []

    async def stream(self, request: object):
        from orchestrator.model.types import Completed

        self.systems.append(request.messages[0].content)  # type: ignore[attr-defined]
        yield Completed(finish_reason="stop")


async def test_caps_reanchor_job_skips_a_prompt_already_anchored(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    recorder = _Recorder()
    monkeypatch.setattr(main, "get_model_client", lambda: recorder)
    monkeypatch.setattr(main, "selected_model", lambda: "tag")
    monkeypatch.setattr(main, "_anchored_warm_key", None)
    monkeypatch.setattr(main, "_caps_report", lambda _peer: (set(), False))
    await main._run_caps_warm()
    first = len(recorder.systems)
    assert first > 0
    # A flap that ends where it began renders the same prompt: nothing to send.
    await main._run_caps_warm()
    assert len(recorder.systems) == first


async def test_a_cancelled_caps_reanchor_job_is_sent_again(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class _Slow(_Recorder):
        async def stream(self, request: object):
            await asyncio.sleep(10)
            yield  # pragma: no cover

    monkeypatch.setattr(main, "get_model_client", lambda: _Slow())
    monkeypatch.setattr(main, "selected_model", lambda: "tag")
    monkeypatch.setattr(main, "_anchored_warm_key", None)
    monkeypatch.setattr(main, "_caps_report", lambda _peer: (set(), False))
    task = asyncio.create_task(main._run_caps_warm())
    await asyncio.sleep(0.05)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert main._anchored_warm_key is None


async def test_caps_reanchor_job_sends_nothing_while_no_phone_has_reported(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    recorder = _Recorder()
    monkeypatch.setattr(main, "get_model_client", lambda: recorder)
    monkeypatch.setattr(main, "selected_model", lambda: "tag")
    monkeypatch.setattr(main, "_caps_report", lambda _peer: None)
    await main._run_caps_warm()
    assert recorder.systems == []


async def test_a_timed_out_caps_reanchor_is_not_recorded_as_anchored(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class _Slow(_Recorder):
        async def stream(self, request: object):
            await asyncio.sleep(10)
            yield  # pragma: no cover

    monkeypatch.setattr(main, "get_model_client", lambda: _Slow())
    monkeypatch.setattr(main, "selected_model", lambda: "tag")
    monkeypatch.setattr(main, "_ANCHOR_TIMEOUT_S", 0.05)
    monkeypatch.setattr(main, "_caps_report", lambda _peer: (set(), False))
    await main._run_caps_warm()
    assert main._anchored_warm_key is None


def test_prefix_digest_tells_apart_tool_sets_of_one_size() -> None:
    from orchestrator.agent import prefix_digest
    from orchestrator.model.types import ModelMessage

    system = ModelMessage(role="system", content="same")
    one, two = _apply(_store()).enabled_tools[:1], _apply(_store()).enabled_tools[1:2]
    assert len(one) == len(two) == 1
    assert prefix_digest(system, one) != prefix_digest(system, two)
    assert prefix_digest(system, one) == prefix_digest(system, list(one))


# --- The last report survives an orchestrator restart (issue #95) ---
#
# The anchor and keep-warm render the tool block from the sole phone's report. A restarted
# orchestrator has none until the phone dials in with its first turn, so it warmed a prompt
# (every phone tool callable) that turn then departed from at token 515: a cold read of the whole
# prompt. The report is kept in the store and restored at startup.


async def _bare_channel(
    on_caps_report: Callable[[str, PeerCaps], None] | None = None,
    on_gated_change: Callable[[], None] | None = None,
    *streams: _Stream,
) -> tuple[SidecarControlChannel, _Attacher]:
    attacher = _Attacher(*streams)
    channel = SidecarControlChannel(
        attacher,  # type: ignore[arg-type]
        on_caps_report=on_caps_report,
        on_gated_change=on_gated_change,
    )
    return channel, attacher


async def test_a_restored_report_renders_the_prompt_before_any_phone_attaches() -> None:
    channel, _ = await _bare_channel()
    channel.restore_caps(
        {_PEER_A: PeerCaps(granted=["alarms"], requestable=["phone_call"], shizuku=True)}
    )
    assert channel.prompt_caps_report() == ({"alarms", "phone_call"}, True)
    assert channel.prompt_caps_report(_PEER_A) == ({"alarms", "phone_call"}, True)
    # Dispatch stays strict: a restored report grants nothing until the phone reports itself.
    assert channel.caps_report() is None
    assert channel.caps_report(_PEER_A) is None


async def test_two_restored_phones_are_policy_only_for_the_peerless_anchor() -> None:
    channel, _ = await _bare_channel()
    channel.restore_caps(
        {
            _PEER_A: PeerCaps(granted=["alarms"], requestable=[], shizuku=False),
            _PEER_B: PeerCaps(granted=["sms"], requestable=[], shizuku=False),
        }
    )
    assert channel.prompt_caps_report() is None
    assert channel.prompt_caps_report(_PEER_A) == ({"alarms"}, False)


async def test_the_first_identical_report_after_a_restart_changes_nothing() -> None:
    fired: list[int] = []
    saved: list[tuple[str, PeerCaps]] = []
    a = _Stream(_PEER_A)
    channel, _ = await _bare_channel(lambda p, c: saved.append((p, c)), lambda: fired.append(1), a)
    channel.restore_caps({_PEER_A: PeerCaps(granted=["alarms"], requestable=[], shizuku=False)})
    await channel.start()
    try:
        await _until(lambda: channel.peers == (_PEER_A,), "attach")
        a.report(["alarms"])
        await _until(lambda: channel.caps_report(_PEER_A) is not None, "report")
        assert fired == []  # the anchor already rendered this report's block
        assert saved == []  # and it is already stored
        a.report(["sms", "alarms", "device_status"])
        await _until(lambda: len(fired) == 1, "a changed report")
        assert saved == [
            (
                _PEER_A,
                PeerCaps(granted=["alarms", "device_status", "sms"], requestable=[], shizuku=False),
            )
        ]
    finally:
        await channel.aclose()


async def test_a_new_report_is_handed_to_the_save_hook_once_per_change() -> None:
    saved: list[tuple[str, PeerCaps]] = []
    a = _Stream(_PEER_A)
    channel, _ = await _bare_channel(lambda p, c: saved.append((p, c)), None, a)
    await channel.start()
    try:
        await _until(lambda: channel.peers == (_PEER_A,), "attach")
        a.report(["sms", "alarms"], shizuku=True, requestable=["phone_call", "bogus"])
        a.report(["alarms", "sms"], shizuku=True, requestable=["phone_call"])
        a.report(["alarms"])
        await _until(lambda: len(saved) == 2, "two changes")
        await asyncio.sleep(0.05)
        assert saved == [
            (
                _PEER_A,
                PeerCaps(granted=["alarms", "sms"], requestable=["phone_call"], shizuku=True),
            ),
            (_PEER_A, PeerCaps(granted=["alarms"], requestable=[], shizuku=False)),
        ]
    finally:
        await channel.aclose()


async def test_a_failing_save_hook_does_not_stop_the_stream() -> None:
    def boom(_peer: str, _caps: PeerCaps) -> None:
        raise RuntimeError("disk full")

    a = _Stream(_PEER_A)
    channel, _ = await _bare_channel(boom, None, a)
    await channel.start()
    try:
        await _until(lambda: channel.peers == (_PEER_A,), "attach")
        a.report(["alarms"])
        await _until(lambda: channel.caps_report(_PEER_A) is not None, "report")
        a.report(["alarms", "sms"])
        await _until(lambda: channel.caps_report(_PEER_A) == ({"alarms", "sms"}, False), "again")
    finally:
        await channel.aclose()


async def test_a_voice_turn_after_a_restart_matches_the_warmed_prompt(
    http: httpx.AsyncClient, wired: InMemoryChatStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The warm after a restart is the voice turn's own prompt, phone report included."""
    first = _Stream(_PEER_A)
    saved: dict[str, PeerCaps] = {}
    old, _ = await _bare_channel(lambda peer, caps: saved.__setitem__(peer, caps), None, first)
    await old.start()
    stt = ScriptedSttClient(
        [Transcript(text="set a timer", duration=1.0, model="parakeet-tdt-0.6b-v2")]
    )
    tts = ScriptedTtsClient([b"OpusHead", b"OpusTags", b"audio"])
    model = ScriptedModelClient(matcher=lambda _r: ScriptedStep(text="Done."))
    app.dependency_overrides[get_stt_client] = lambda: stt
    app.dependency_overrides[get_tts_client] = lambda: tts
    app.dependency_overrides[voice.get_model_client] = lambda: model
    try:
        # Life before the restart: the phone reports once and the report is stored.
        first.report(["alarms", "device_status"], requestable=["phone_call"])
        await _until(lambda: saved, "the report to be saved")
        await old.aclose()

        # The restart: a new channel with nothing attached, then the stored report restored.
        second = _Stream(_PEER_A)
        fresh, _ = await _bare_channel(None, None, second)
        monkeypatch.setattr(main, "_control_channel", lambda: fresh)
        for peer, caps in saved.items():
            wired.save_peer_caps(peer, caps)
        main._restore_caps()
        warm_system, warm_tools = PromptAssembler().build_system(main._anchor_context())
        assert "send_sms" not in {t.name for t in warm_tools}

        # The phone dials in, reports the same thing, and speaks.
        await fresh.start()
        second.report(["alarms", "device_status"], requestable=["phone_call"])
        await _until(lambda: fresh.caps_report(_PEER_A) is not None, "the phone's report")
        post, _audio, _events = await run_turn(
            http, "caps-voice-restart", extra_headers={"X-Sotto-Peer": _PEER_A}
        )
        assert post.status_code == 200
        request = model.calls[0]
        assert request.tools == warm_tools
        assert request.messages[0].content == warm_system.content
        await fresh.aclose()
    finally:
        app.dependency_overrides.pop(get_stt_client, None)
        app.dependency_overrides.pop(get_tts_client, None)
        app.dependency_overrides.pop(voice.get_model_client, None)


async def test_a_changed_report_is_stored_and_a_locked_store_is_left_alone(
    wired: InMemoryChatStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    caps = PeerCaps(granted=["alarms"], requestable=["phone_call"], shizuku=False)
    monkeypatch.setattr(main, "_store_locked", lambda: True)
    main._persist_caps(_PEER_A, caps)
    await asyncio.sleep(0.05)
    assert wired.load_peer_caps() == {}
    monkeypatch.setattr(main, "_store_locked", lambda: False)
    main._persist_caps(_PEER_A, caps)
    await _until(lambda: wired.load_peer_caps() == {_PEER_A: caps}, "the report to be stored")


async def test_a_store_that_fails_to_save_or_load_never_raises(
    wired: InMemoryChatStore, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def boom(*_a: object) -> None:
        raise OSError("disk detail that must not be logged")

    monkeypatch.setattr(wired, "save_peer_caps", boom)
    monkeypatch.setattr(wired, "load_peer_caps", boom)
    channel, _ = await _bare_channel()
    monkeypatch.setattr(main, "_control_channel", lambda: channel)
    with caplog.at_level("WARNING", logger="orchestrator.main"):
        main._persist_caps(_PEER_A, PeerCaps(granted=[], requestable=[], shizuku=False))
        await asyncio.sleep(0.05)
        main._restore_caps()
    assert channel.prompt_caps_report(_PEER_A) is None
    text = " ".join(r.getMessage() for r in caplog.records)
    assert "OSError" in text
    assert "disk detail" not in text
