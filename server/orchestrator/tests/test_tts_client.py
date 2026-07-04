# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Tests for the TTS client boundary and the Kokoro backend.

The Kokoro backend is exercised with a mocked httpx transport so no live
Kokoro-FastAPI server or model is needed. These assert the request shape and the
streaming proxy behavior from docs/specs/audio.md section 6.
"""

from __future__ import annotations

import json

import httpx
import pytest

from orchestrator.tts.backends.kokoro import KokoroTtsClient
from orchestrator.tts.types import (
    SpeakRequest,
    TtsBadRequestError,
    TtsUnavailableError,
)


def _request() -> SpeakRequest:
    return SpeakRequest(
        input="Your ten minute timer is set.",
        model="kokoro",
        voice="af_heart",
    )


def _client(handler) -> KokoroTtsClient:
    transport = httpx.MockTransport(handler)
    http = httpx.AsyncClient(transport=transport, base_url="http://tts")
    return KokoroTtsClient(
        base_url="http://tts", model="kokoro", voice="af_heart", http_client=http
    )


async def _drain(client: KokoroTtsClient, request: SpeakRequest) -> bytes:
    chunks = [chunk async for chunk in client.speak(request)]
    return b"".join(chunks)


async def test_speak_posts_json_and_streams_audio_bytes() -> None:
    captured: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["path"] = request.url.path
        captured["body"] = json.loads(request.content)
        return httpx.Response(
            200,
            content=b"OggS-opus-audio",
            headers={"content-type": "audio/ogg; codecs=opus"},
        )

    audio = await _drain(_client(handler), _request())

    assert captured["path"] == "/v1/audio/speech"
    # The turn parameters ride as a JSON body (audio.md section 6.1), and the
    # loop always streams sentence by sentence.
    assert captured["body"]["input"] == "Your ten minute timer is set."
    assert captured["body"]["voice"] == "af_heart"
    assert captured["body"]["model"] == "kokoro"
    assert captured["body"]["stream"] is True
    # Audio is a raw binary body, never base64 in JSON (audio.md section 2).
    assert audio == b"OggS-opus-audio"


async def test_speak_falls_back_to_configured_voice_and_model() -> None:
    captured: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["body"] = json.loads(request.content)
        return httpx.Response(200, content=b"audio")

    request = SpeakRequest(input="hello", model="", voice="")
    await _drain(_client(handler), request)

    # An empty voice or model resolves to the configured default so a bare
    # request still names a real voice.
    assert captured["body"]["voice"] == "af_heart"
    assert captured["body"]["model"] == "kokoro"


async def test_speak_maps_client_fault_to_bad_request() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(400, json={"error": "empty input"})

    with pytest.raises(TtsBadRequestError):
        await _drain(_client(handler), _request())


async def test_speak_maps_server_error_to_unavailable() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(503)

    with pytest.raises(TtsUnavailableError):
        await _drain(_client(handler), _request())


async def test_speak_maps_transport_error_to_unavailable() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("no route to Kokoro")

    with pytest.raises(TtsUnavailableError):
        await _drain(_client(handler), _request())


async def test_health_true_on_200() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/health"
        return httpx.Response(200, json={"status": "ok"})

    assert await _client(handler).health() is True


async def test_health_false_on_transport_error() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("down")

    assert await _client(handler).health() is False
