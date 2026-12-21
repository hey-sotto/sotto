# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors

"""Tests for the STT client boundary and the Parakeet backend.

The Parakeet backend is exercised with a mocked httpx transport so no live
recognizer or model is needed. These assert the request
shape and the verbose_json normalization from docs/specs/audio.md section 5.
"""

from __future__ import annotations

import httpx

from orchestrator.stt.backends.parakeet import ParakeetSttClient
from orchestrator.stt.testing import ScriptedSttClient
from orchestrator.stt.types import (
    SttBadAudioError,
    SttUnavailableError,
    TranscribeRequest,
    Transcript,
)


def _request() -> TranscribeRequest:
    return TranscribeRequest(
        audio=b"OggS-fake-opus-bytes",
        content_type="audio/ogg; codecs=opus",
        model="parakeet-tdt-0.6b-v2",
        language="en",
    )


def _verbose_json() -> dict:
    return {
        "task": "transcribe",
        "language": "en",
        "duration": 2.34,
        "text": "set a timer for ten minutes",
        "segments": [
            {
                "id": 0,
                "seek": 0,
                "start": 0.18,
                "end": 2.34,
                "text": "set a timer for ten minutes",
                "avg_logprob": -0.21,
                "no_speech_prob": 0.01,
                "compression_ratio": 1.04,
            }
        ],
        "model": "parakeet-tdt-0.6b-v2-resolved",
    }


def _client(handler) -> ParakeetSttClient:
    transport = httpx.MockTransport(handler)
    http = httpx.AsyncClient(transport=transport, base_url="http://stt")
    return ParakeetSttClient(base_url="http://stt", model="parakeet-tdt-0.6b-v2", http_client=http)


async def test_transcribe_posts_multipart_and_parses_verbose_json() -> None:
    captured: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["path"] = request.url.path
        captured["content_type"] = request.headers.get("content-type", "")
        captured["body"] = request.content
        return httpx.Response(200, json=_verbose_json())

    transcript = await _client(handler).transcribe(_request())

    assert captured["path"] == "/v1/audio/transcriptions"
    assert captured["content_type"].startswith("multipart/form-data")
    # The audio rides as a binary file part, never base64 in JSON (audio.md 2).
    assert b"OggS-fake-opus-bytes" in captured["body"]
    assert b"parakeet-tdt-0.6b-v2" in captured["body"]
    assert transcript.text == "set a timer for ten minutes"
    assert transcript.language == "en"
    assert transcript.duration == 2.34
    assert transcript.model == "parakeet-tdt-0.6b-v2-resolved"
    assert len(transcript.segments) == 1
    assert transcript.segments[0].start == 0.18
    assert transcript.segments[0].text == "set a timer for ten minutes"


async def test_transcribe_records_decode_diagnostics() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=_verbose_json())

    transcript = await _client(handler).transcribe(_request())

    # rtf is derived from decode wall-clock over audio duration when the backend
    # does not report it, so x_sotto diagnostics are always populated (audio.md 5.2).
    assert transcript.decode_ms is not None
    assert transcript.decode_ms >= 0


async def test_transcribe_missing_model_echo_falls_back_to_requested_tag() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        payload = _verbose_json()
        del payload["model"]
        return httpx.Response(200, json=payload)

    transcript = await _client(handler).transcribe(_request())

    assert transcript.model == "parakeet-tdt-0.6b-v2"


async def test_transcribe_non_2xx_raises_unavailable() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(503, json={"error": "model loading"})

    try:
        await _client(handler).transcribe(_request())
    except SttUnavailableError:
        return
    raise AssertionError("expected SttUnavailableError on a 503 backend")


async def test_transcribe_backend_bad_audio_4xx_raises_bad_audio() -> None:
    # A recognizer that decodes the utterance and rejects it (undecodable or too
    # short) returns a 4xx. That is terminal and the caller's fault, not a
    # transient outage, so it must not be reported as unavailable (audio.md 5.2).
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(422, json={"error": "could not decode audio"})

    try:
        await _client(handler).transcribe(_request())
    except SttBadAudioError:
        return
    raise AssertionError("expected SttBadAudioError on a 4xx backend response")


async def test_transcribe_transport_error_raises_unavailable() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused")

    try:
        await _client(handler).transcribe(_request())
    except SttUnavailableError:
        return
    raise AssertionError("expected SttUnavailableError when the backend is unreachable")


async def test_health_true_when_probe_ok() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/health"
        return httpx.Response(200, json={"status": "ok"})

    assert await _client(handler).health() is True


async def test_health_false_on_error() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(503)

    assert await _client(handler).health() is False


async def test_base_url_path_prefix_is_preserved() -> None:
    seen: dict[str, str] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        return httpx.Response(200, json=_verbose_json())

    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    client = ParakeetSttClient(
        base_url="http://gw:3000/api/stt", model="parakeet-tdt-0.6b-v2", http_client=http
    )

    await client.transcribe(_request())

    assert seen["url"] == "http://gw:3000/api/stt/v1/audio/transcriptions"


async def test_scripted_client_returns_queued_transcript() -> None:
    scripted = ScriptedSttClient([Transcript(text="hello world", language="en", duration=1.0)])

    transcript = await scripted.transcribe(_request())

    assert transcript.text == "hello world"
    assert len(scripted.calls) == 1
    assert scripted.calls[0].model == "parakeet-tdt-0.6b-v2"


async def test_scripted_client_can_raise_unavailable() -> None:
    scripted = ScriptedSttClient(unavailable=True)

    try:
        await scripted.transcribe(_request())
    except SttUnavailableError:
        return
    raise AssertionError("expected the scripted client to raise when unavailable")
