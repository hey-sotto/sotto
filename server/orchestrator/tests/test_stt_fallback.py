# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors

"""Tests for the whisper.cpp backend and the STT switchover logic.

the Mac recognizer (Parakeet TDT 0.6B v2, CPU) is primary; whisper.cpp is the multilingual fallback
and the container-path recognizer (server/stt/README.md, docs/specs/audio.md
section 5). :class:`FallbackSttClient` is the switchover: it serves from the
primary recognizer and fails over to the secondary when the primary is
unavailable, without a live recognizer, model, or GPU in the loop.
"""

from __future__ import annotations

import httpx

from orchestrator.audio import build_stt_client
from orchestrator.config import DEFAULT_STT_FALLBACK_MODEL, SttConfig
from orchestrator.stt.backends.parakeet import ParakeetSttClient
from orchestrator.stt.backends.whisper import WhisperCppSttClient
from orchestrator.stt.fallback import FallbackSttClient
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
        "segments": [],
        "model": "whisper-large-v3-turbo",
    }


# --- The whisper.cpp backend speaks the same OpenAI-compatible shape -----------


async def test_whisper_backend_posts_multipart_and_parses_verbose_json() -> None:
    captured: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["path"] = request.url.path
        captured["content_type"] = request.headers.get("content-type", "")
        captured["body"] = request.content
        return httpx.Response(200, json=_verbose_json())

    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    client = WhisperCppSttClient(
        base_url="http://whisper", model="whisper-large-v3-turbo", http_client=http
    )

    transcript = await client.transcribe(_request())

    assert captured["path"] == "/v1/audio/transcriptions"
    assert captured["content_type"].startswith("multipart/form-data")
    assert b"OggS-fake-opus-bytes" in captured["body"]
    assert transcript.text == "set a timer for ten minutes"
    assert transcript.model == "whisper-large-v3-turbo"


async def test_whisper_backend_transport_error_raises_unavailable() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused")

    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    client = WhisperCppSttClient(base_url="http://whisper", model="w", http_client=http)

    try:
        await client.transcribe(_request())
    except SttUnavailableError as exc:
        # The message names the backend so a switchover log says which leg failed.
        assert "whisper" in str(exc)
        return
    raise AssertionError("expected SttUnavailableError when whisper.cpp is unreachable")


# --- The switchover logic -----------------------------------------------------


async def test_switchover_uses_primary_when_it_answers() -> None:
    primary = ScriptedSttClient([Transcript(text="from parakeet", model="parakeet-tdt-0.6b-v2")])
    fallback = ScriptedSttClient([Transcript(text="from whisper", model="whisper")])
    client = FallbackSttClient(primary, fallback)

    transcript = await client.transcribe(_request())

    assert transcript.text == "from parakeet"
    # The fallback is never touched while the primary serves.
    assert fallback.calls == []


async def test_switchover_fails_over_when_primary_unavailable() -> None:
    primary = ScriptedSttClient(unavailable=True)
    fallback = ScriptedSttClient([Transcript(text="from whisper", model="whisper")])
    client = FallbackSttClient(primary, fallback)

    transcript = await client.transcribe(_request())

    assert transcript.text == "from whisper"
    assert len(primary.calls) == 1
    assert len(fallback.calls) == 1


async def test_switchover_does_not_fail_over_on_bad_audio() -> None:
    # A recognizer that decoded the utterance and rejected it (too short or
    # undecodable) is terminal: the same bytes fail on the fallback too, so the
    # switchover re-raises rather than wasting a second decode (audio.md 5.2).
    primary = ScriptedSttClient(bad_audio=True)
    fallback = ScriptedSttClient([Transcript(text="from whisper", model="whisper")])
    client = FallbackSttClient(primary, fallback)

    try:
        await client.transcribe(_request())
    except SttBadAudioError:
        assert fallback.calls == []
        return
    raise AssertionError("expected SttBadAudioError to be terminal, no failover")


async def test_switchover_raises_unavailable_when_both_are_down() -> None:
    primary = ScriptedSttClient(unavailable=True)
    fallback = ScriptedSttClient(unavailable=True)
    client = FallbackSttClient(primary, fallback)

    try:
        await client.transcribe(_request())
    except SttUnavailableError:
        assert len(primary.calls) == 1
        assert len(fallback.calls) == 1
        return
    raise AssertionError("expected SttUnavailableError when both recognizers are down")


async def test_switchover_health_true_when_primary_up() -> None:
    primary = ScriptedSttClient(healthy=True)
    fallback = ScriptedSttClient(unavailable=True)

    assert await FallbackSttClient(primary, fallback).health() is True


async def test_switchover_health_true_when_only_fallback_up() -> None:
    primary = ScriptedSttClient(unavailable=True)
    fallback = ScriptedSttClient(healthy=True)

    assert await FallbackSttClient(primary, fallback).health() is True


async def test_switchover_health_false_when_both_down() -> None:
    primary = ScriptedSttClient(unavailable=True)
    fallback = ScriptedSttClient(unavailable=True)

    assert await FallbackSttClient(primary, fallback).health() is False


async def test_switchover_aclose_closes_both_owned_backends() -> None:
    # The composite owns two httpx-backed backends, so closing it must release
    # both. A backend without an aclose (the scripted fake) is skipped, not fatal.
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=_verbose_json())

    primary = ParakeetSttClient(base_url="http://stt", model="parakeet-tdt-0.6b-v2")
    fallback = WhisperCppSttClient(base_url="http://whisper", model="w")
    client = FallbackSttClient(primary, fallback)

    await client.aclose()

    assert primary._client.is_closed
    assert fallback._client.is_closed


# --- Wiring: build_stt_client picks the switchover only when configured -------


def test_build_stt_client_is_plain_primary_without_fallback() -> None:
    config = SttConfig(base_url="http://stt", model="parakeet-tdt-0.6b-v2")

    client = build_stt_client(config)

    assert isinstance(client, ParakeetSttClient)


def test_build_stt_client_wraps_in_switchover_when_fallback_configured() -> None:
    config = SttConfig(
        base_url="http://stt",
        model="parakeet-tdt-0.6b-v2",
        fallback_url="http://whisper",
        fallback_model=DEFAULT_STT_FALLBACK_MODEL,
    )

    client = build_stt_client(config)

    assert isinstance(client, FallbackSttClient)
