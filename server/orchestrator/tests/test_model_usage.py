# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Tests for the in-flight model usage registry and the turns that hold it (#418).

A switch must not unload a model that a running turn still sends requests to, so
every turn holds the tag it read for as long as it runs. These cover the registry
itself, and that the text path (buffered, streamed, the memory capture after a
streamed reply, and a new chat's title), a failed turn, and the voice path all hold
the model while they use it and let go once they end.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator, Iterator
from pathlib import Path

import httpx
import pytest

from orchestrator import main, voice
from orchestrator.audio import get_stt_client, get_tts_client
from orchestrator.main import app, get_model_client
from orchestrator.memory_capture import CaptureConfig
from orchestrator.model.testing import ScriptedModelClient, ScriptedStep
from orchestrator.model.types import ModelEvent, ModelRequest
from orchestrator.model_prefs import ModelPrefs
from orchestrator.model_usage import ModelUsage, model_usage
from orchestrator.store import InMemoryChatStore
from orchestrator.stt.testing import ScriptedSttClient
from orchestrator.stt.types import Transcript
from orchestrator.tts.testing import ScriptedTtsClient

_TAG = "held:model"


class _UsageProbe(ScriptedModelClient):
    """A scripted client that records how many holds its model has at each call."""

    def __init__(self) -> None:
        super().__init__(matcher=lambda _request: ScriptedStep(text="Okay, done."))
        self.holds: list[int] = []

    async def stream(self, request: ModelRequest) -> AsyncIterator[ModelEvent]:
        """Record the live holds on the requested model, then answer as scripted.

        Arguments:
            request: The model request.

        Yields:
            The scripted events.
        """
        self.holds.append(model_usage.in_use(request.model))
        async for event in super().stream(request):
            yield event


@pytest.fixture
def probe(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[_UsageProbe]:
    """Run every turn on ``_TAG`` against a probing model client."""
    monkeypatch.setattr(main, "model_prefs", ModelPrefs(tmp_path / "prefs.json"))
    monkeypatch.setenv("SOTTO_MODEL", _TAG)
    monkeypatch.setattr("orchestrator.main.store", InMemoryChatStore())
    monkeypatch.setattr("orchestrator.main._default_project_id", None)
    client = _UsageProbe()
    app.dependency_overrides[get_model_client] = lambda: client
    app.dependency_overrides[voice.get_model_client] = lambda: client
    yield client
    app.dependency_overrides.pop(get_model_client, None)
    app.dependency_overrides.pop(voice.get_model_client, None)


@pytest.fixture
async def http() -> AsyncIterator[httpx.AsyncClient]:
    """Yield an ASGI-backed HTTP client bound to the app."""
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as ac:
        yield ac


async def test_wait_idle_returns_at_once_for_an_unused_tag() -> None:
    """A tag nobody holds is already idle."""
    assert await ModelUsage().wait_idle("free:model", 0.01) is True


async def test_wait_idle_waits_for_the_last_hold() -> None:
    """The wait ends when the last of several holds is released, not before."""
    usage = ModelUsage()
    first = usage.acquire("m:1")
    second = usage.acquire("m:1")
    waiter = asyncio.create_task(usage.wait_idle("m:1", 5))
    first.release()
    await asyncio.sleep(0)
    assert not waiter.done()
    second.release()
    assert await waiter is True
    assert usage.in_use("m:1") == 0


async def test_wait_idle_times_out_while_held() -> None:
    """A hold that outlives the bound makes the wait report a timeout."""
    usage = ModelUsage()
    usage.acquire("m:1")
    assert await usage.wait_idle("m:1", 0.01) is False


async def test_a_lease_releases_once_and_tags_are_canonical() -> None:
    """Releasing a lease twice counts once, and a bare name counts as `:latest`."""
    usage = ModelUsage()
    lease = usage.acquire("bare")
    other = usage.acquire("bare:latest")
    assert usage.in_use("bare:latest") == 2
    lease.release()
    lease.release()
    assert usage.in_use("bare") == 1
    other.release()
    assert usage.in_use("bare") == 0


async def test_hold_releases_when_the_block_raises() -> None:
    """The context manager gives the hold back however the block ends."""
    usage = ModelUsage()
    with pytest.raises(RuntimeError):
        async with usage.hold("m:1"):
            assert usage.in_use("m:1") == 1
            raise RuntimeError("turn failed")
    assert usage.in_use("m:1") == 0


async def test_a_turn_that_outlives_an_unload_is_logged(caplog: pytest.LogCaptureFixture) -> None:
    """A turn still holding a tag that was unloaded anyway is named when it ends."""
    usage = ModelUsage()
    lease = usage.acquire("m:1")
    usage.note_unloaded_while_in_use("m:1")
    with caplog.at_level(logging.WARNING, logger="orchestrator.model_usage"):
        lease.release()
    assert "finished after m:1 was unloaded" in caplog.text


async def test_a_buffered_turn_holds_its_model(probe: _UsageProbe, http: httpx.AsyncClient) -> None:
    """The buffered completion holds the model while it runs and releases it after.

    The new chat's title call after the reply (#396) runs under the same hold.
    """
    response = await http.post(
        "/v1/chat/completions",
        json={"model": "sotto", "messages": [{"role": "user", "content": "hi"}]},
    )
    assert response.status_code == 200
    assert probe.holds == [1, 1], "the reply and the title should each see the hold"
    assert model_usage.in_use(_TAG) == 0


async def test_a_streamed_turn_and_its_capture_hold_the_model(
    probe: _UsageProbe, http: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The streamed reply, the memory capture, and the chat title all run under the hold."""
    monkeypatch.setattr(main, "_capture_config", CaptureConfig(enabled=True))
    response = await http.post(
        "/v1/chat/completions",
        json={
            "model": "sotto",
            "stream": True,
            "messages": [{"role": "user", "content": "I live in Lisbon"}],
        },
    )
    assert response.status_code == 200
    assert response.text
    assert probe.holds == [1, 1, 1], "the reply, capture, and title should each see the hold"
    assert model_usage.in_use(_TAG) == 0


async def test_a_turn_that_fails_before_running_releases_its_hold(
    probe: _UsageProbe, http: httpx.AsyncClient
) -> None:
    """A routing failure after the model was read gives the hold back."""
    response = await http.post(
        "/v1/chat/completions",
        json={"model": "sotto", "messages": [{"role": "user", "content": "hi"}]},
        headers={"X-Sotto-Project-Id": "no-such-project"},
    )
    assert response.status_code == 404
    assert probe.calls == []
    assert model_usage.in_use(_TAG) == 0


async def test_a_voice_turn_holds_its_model(probe: _UsageProbe, http: httpx.AsyncClient) -> None:
    """The voice reply runs under the hold, which ends with the turn."""
    stt = ScriptedSttClient([Transcript(text="what time is it", duration=1.0, model="parakeet")])  # type: ignore[arg-type]
    tts = ScriptedTtsClient([b"OpusHead", b"OpusTags", b"audio"])  # type: ignore[arg-type]
    app.dependency_overrides[get_stt_client] = lambda: stt
    app.dependency_overrides[get_tts_client] = lambda: tts
    try:
        headers = {"X-Sotto-Contract": "1"}
        audio = asyncio.create_task(
            http.get("/v1/voice/turn/usage-turn/audio", headers={**headers, "Accept": "audio/ogg"})
        )
        drive = await http.post(
            "/v1/voice/turn?turn_id=usage-turn",
            content=b"ogg-opus-uplink",
            headers={**headers, "Content-Type": "audio/ogg; codecs=opus"},
        )
        await audio
    finally:
        app.dependency_overrides.pop(get_stt_client, None)
        app.dependency_overrides.pop(get_tts_client, None)
    assert drive.status_code == 200
    assert "event: done" in drive.text
    assert probe.holds == [1]
    assert model_usage.in_use(_TAG) == 0


async def test_a_lease_runs_its_release_hook_once() -> None:
    """The release hook fires on the first release only, after the claim is back."""
    usage = ModelUsage()
    seen: list[int] = []
    lease = usage.acquire("m:1", on_release=lambda: seen.append(usage.in_use("m:1")))
    lease.release()
    lease.release()
    assert seen == [0]
