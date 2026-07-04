# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Tests for POST /v1/audio/speech (audio.md section 6).

The endpoint is exercised against the ASGI app with the TTS client dependency
overridden by an in-process scripted fake, so no live Kokoro-FastAPI server is
needed. These assert the streaming proxy, the content type per response format,
the selectable voice, and the error codes the audio contract specifies.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Iterator

import httpx
import pytest

from orchestrator.audio import get_tts_client
from orchestrator.main import app
from orchestrator.tts.testing import ScriptedTtsClient


@pytest.fixture
def scripted() -> Iterator[ScriptedTtsClient]:
    """Override the endpoint's TTS client with a scripted fake for the test."""
    fake = ScriptedTtsClient([b"OpusHead", b"OpusTags", b"audio-sentence-one"])
    app.dependency_overrides[get_tts_client] = lambda: fake
    yield fake
    app.dependency_overrides.pop(get_tts_client, None)


def _install(fake: ScriptedTtsClient) -> None:
    app.dependency_overrides[get_tts_client] = lambda: fake


@pytest.fixture
async def client() -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as ac:
        yield ac


async def test_streams_opus_and_sets_content_type(
    client: httpx.AsyncClient, scripted: ScriptedTtsClient
) -> None:
    resp = await client.post(
        "/v1/audio/speech",
        json={"input": "Your ten minute timer is set.", "voice": "af_heart"},
    )

    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("audio/ogg")
    assert resp.headers["x-sotto-contract"] == "1"
    # The orchestrator proxies the backend chunks in order, OpusHead first.
    assert resp.content == b"OpusHeadOpusTagsaudio-sentence-one"


async def test_pcm_response_format_sets_pcm_content_type(
    client: httpx.AsyncClient, scripted: ScriptedTtsClient
) -> None:
    resp = await client.post(
        "/v1/audio/speech",
        json={"input": "hello", "response_format": "pcm"},
    )

    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("audio/pcm")


async def test_selectable_voice_is_forwarded(
    client: httpx.AsyncClient, scripted: ScriptedTtsClient
) -> None:
    await client.post("/v1/audio/speech", json={"input": "hi", "voice": "am_michael"})

    assert scripted.calls[0].voice == "am_michael"


async def test_default_voice_used_when_omitted(
    client: httpx.AsyncClient, scripted: ScriptedTtsClient
) -> None:
    await client.post("/v1/audio/speech", json={"input": "hi"})

    # A request that names no voice resolves to the configured default so the
    # backend always receives a real voice id.
    assert scripted.calls[0].voice == "af_heart"


async def test_missing_input_is_422(client: httpx.AsyncClient, scripted: ScriptedTtsClient) -> None:
    resp = await client.post("/v1/audio/speech", json={"voice": "af_heart"})

    assert resp.status_code == 422


async def test_blank_input_is_422(client: httpx.AsyncClient, scripted: ScriptedTtsClient) -> None:
    resp = await client.post("/v1/audio/speech", json={"input": "   "})

    assert resp.status_code == 422


async def test_out_of_range_speed_is_422(
    client: httpx.AsyncClient, scripted: ScriptedTtsClient
) -> None:
    resp = await client.post("/v1/audio/speech", json={"input": "hi", "speed": 3.0})

    assert resp.status_code == 422


async def test_unknown_response_format_is_422(
    client: httpx.AsyncClient, scripted: ScriptedTtsClient
) -> None:
    resp = await client.post("/v1/audio/speech", json={"input": "hi", "response_format": "mp3"})

    assert resp.status_code == 422


async def test_contract_version_mismatch_is_426(
    client: httpx.AsyncClient, scripted: ScriptedTtsClient
) -> None:
    resp = await client.post(
        "/v1/audio/speech",
        json={"input": "hi"},
        headers={"X-Sotto-Contract": "2"},
    )

    assert resp.status_code == 426


async def test_unavailable_backend_returns_503_with_retry_after(
    client: httpx.AsyncClient,
) -> None:
    _install(ScriptedTtsClient(unavailable=True))
    try:
        resp = await client.post("/v1/audio/speech", json={"input": "hi"})
    finally:
        app.dependency_overrides.pop(get_tts_client, None)

    assert resp.status_code == 503
    assert resp.headers["retry-after"] == "2"


async def test_bad_request_backend_returns_422(
    client: httpx.AsyncClient,
) -> None:
    _install(ScriptedTtsClient(bad_request=True))
    try:
        resp = await client.post("/v1/audio/speech", json={"input": "hi"})
    finally:
        app.dependency_overrides.pop(get_tts_client, None)

    assert resp.status_code == 422


async def test_stream_audio_closes_source_on_early_close() -> None:
    """A barge-in (consumer closes early) tears down the synthesizer stream.

    The downlink helper must close its source generator in a finally so the
    Kokoro connection is released promptly rather than left for GC (audio.md
    section 7.3, stop synthesis on early close).
    """
    from orchestrator.audio import _stream_audio

    finalized = {"closed": False}

    async def source() -> AsyncIterator[bytes]:
        try:
            yield b"one"
            yield b"two"
        finally:
            finalized["closed"] = True

    wrapped = _stream_audio(b"header", has_audio=True, source=source())
    assert await anext(wrapped) == b"header"
    assert await anext(wrapped) == b"one"

    # Simulate the client closing the downlink mid-stream (barge-in).
    await wrapped.aclose()

    assert finalized["closed"] is True
