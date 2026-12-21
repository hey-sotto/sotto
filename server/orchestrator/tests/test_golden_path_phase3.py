# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors

"""Phase 3 golden-path end-to-end test (testing.md section 8).

This is the single automated test that proves the Phase 3 voice loop is real on
the server side: a fixed WAV clip is transcribed by the STT service, the
transcript flows through the text loop, and the reply is synthesized back to
non-empty audio in the contracted downlink format (audio.md section 3.2). It is
the server-side companion to the client voice state machine, which is proven in
the app's own ``test:ci`` suite.

The loop is exercised through the three composable OpenAI-compatible primitives
(audio.md sections 5, 6, and the chat endpoint), which is exactly the degraded
fallback every client must implement (audio.md section 7.4): transcribe, reason,
synthesize. The fused ``/v1/voice/turn`` endpoint that pipelines the same three
stages, its SSE framing, and barge-in are covered by ``test_voice_turn.py`` and
``test_voice_pipeline.py``.

Everything runs against an on-disk SQLite store, a deterministic fixture
recognizer that decodes the bundled WAV with the standard library, a scripted
synthesizer that emits Ogg/Opus container bytes, and the in-process fake model
client: no microphone, no GPU, no network, and no real model tag. The whole flow
is therefore ``test:ci`` and a runner can close on it (testing.md section 2). The
same bundled WAV fixture is replayed against the real recognizer and Kokoro in the
``test:hardware`` acceptance slice.
"""

from __future__ import annotations

import io
import json
import wave
from collections.abc import AsyncIterator, Iterator
from pathlib import Path

import httpx
import pytest

from orchestrator.audio import get_stt_client, get_tts_client
from orchestrator.main import app, get_model_client
from orchestrator.model.testing import ScriptedModelClient, ScriptedStep
from orchestrator.sql_store import build_store
from orchestrator.store import ChatStore
from orchestrator.stt.types import (
    SttBadAudioError,
    TranscribeRequest,
    Transcript,
    TranscriptSegment,
)
from orchestrator.tts.testing import ScriptedTtsClient

# The bundled fixtures: a real 16 kHz mono WAV clip and the manifest that pairs it
# with its expected transcript. The path is injected here rather than pulled from a
# model, so the fixture ships with the test and CI needs no download (testing.md
# section 8: bundled fixtures, config-injected paths).
_FIXTURES = Path(__file__).parent / "fixtures" / "voice"
_MANIFEST = json.loads((_FIXTURES / "set_a_timer.json").read_text())

# The fixed reply the fake model emits for the turn. Two sentences so the reply is
# non-trivial and the synthesized downlink carries more than a single fragment.
FAKE_REPLY = "Your ten minute timer is set. It will ring shortly."

# Ogg/Opus container bytes for the fake synthesizer: the ``OggS`` capture pattern
# and an ``OpusHead`` identification header lead, then one page of audio. The real
# Kokoro backend emits genuine Opus; CI asserts the contracted container framing
# and a non-empty body, not acoustic quality (testing.md section 8 audio-format
# note).
_OGG_OPUS_CHUNKS = [b"OggS\x00\x02OpusHead\x01\x01", b"OggS\x00\x00opus-audio-page"]


class FixtureSttClient:
    """A deterministic recognizer that decodes the bundled WAV fixture.

    Unlike the fully scripted fake, this one actually reads the uplink bytes: it
    decodes the WAV with the standard library, checks the clip matches the format
    the manifest declares, and only then returns the paired transcript with a
    duration derived from the real audio. A body that is not the expected WAV is
    rejected as bad audio, so the golden path proves a WAV clip genuinely reaches
    and is consumed by the STT service (audio.md section 5), not merely that a
    canned string is returned.

    Arguments:
        transcript: The expected transcript paired with the fixture, returned on a
            successful decode.
        sample_rate: The sample rate the fixture must decode to, in Hz.
        channels: The channel count the fixture must decode to.
    """

    def __init__(self, transcript: str, *, sample_rate: int, channels: int) -> None:
        self._transcript = transcript
        self._sample_rate = sample_rate
        self._channels = channels
        self.calls: list[TranscribeRequest] = []

    async def transcribe(self, request: TranscribeRequest) -> Transcript:
        """Decode the uplink WAV and return the paired transcript."""
        self.calls.append(request)
        try:
            with wave.open(io.BytesIO(request.audio), "rb") as clip:
                channels = clip.getnchannels()
                rate = clip.getframerate()
                frames = clip.getnframes()
        except (wave.Error, EOFError) as exc:
            raise SttBadAudioError("uplink is not a decodable WAV clip") from exc
        if channels != self._channels or rate != self._sample_rate or frames == 0:
            raise SttBadAudioError("uplink WAV does not match the fixture format")
        duration = round(frames / rate, 3)
        return Transcript(
            text=self._transcript,
            language=request.language,
            duration=duration,
            segments=[
                TranscriptSegment(id=0, seek=0, start=0.0, end=duration, text=self._transcript)
            ],
            model=request.model,
        )

    async def health(self) -> bool:
        """The fixture recognizer is always reachable."""
        return True


@pytest.fixture
async def client() -> AsyncIterator[httpx.AsyncClient]:
    """Yield an ASGI-backed HTTP client bound to the app."""
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as ac:
        yield ac


@pytest.fixture(autouse=True)
def sqlite_store(
    tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch
) -> ChatStore:
    """Back the app with a fresh, migrated on-disk SQLite store (testing.md 8)."""
    db_path = tmp_path_factory.mktemp("golden3") / "app.db"
    fresh = build_store(f"sqlite+pysqlite:///{db_path}")
    monkeypatch.setattr("orchestrator.main.store", fresh)
    monkeypatch.setattr("orchestrator.main._default_project_id", None)
    return fresh


@pytest.fixture(autouse=True)
def voice_backends() -> Iterator[dict[str, object]]:
    """Override STT, TTS, and the model with deterministic voice-loop fakes.

    The recognizer decodes the real WAV fixture, the synthesizer emits Ogg/Opus
    container bytes, and the model returns the fixed reply for every turn. All are
    injected via ``dependency_overrides`` so no live recognizer, synthesizer, GPU,
    or network is touched.
    """
    stt = FixtureSttClient(
        _MANIFEST["expected_transcript"],
        sample_rate=_MANIFEST["sample_rate"],
        channels=_MANIFEST["channels"],
    )
    tts = ScriptedTtsClient(list(_OGG_OPUS_CHUNKS))
    model = ScriptedModelClient(
        matcher=lambda _request: ScriptedStep(text=FAKE_REPLY, chunk_size=4)
    )

    app.dependency_overrides[get_stt_client] = lambda: stt
    app.dependency_overrides[get_tts_client] = lambda: tts
    app.dependency_overrides[get_model_client] = lambda: model
    yield {"stt": stt, "tts": tts, "model": model}
    app.dependency_overrides.pop(get_stt_client, None)
    app.dependency_overrides.pop(get_tts_client, None)
    app.dependency_overrides.pop(get_model_client, None)


def _reconstruct_streamed_reply(body: str) -> str:
    """Reconstruct the assistant reply from an SSE completion body.

    Concatenates every ``delta.content`` across the ``chat.completion.chunk``
    events in arrival order, stopping at the ``data: [DONE]`` sentinel, which is
    exactly how the TTS stage reassembles the reply it speaks.

    Arguments:
        body: The full ``text/event-stream`` response body.

    Returns:
        The concatenated assistant text.
    """
    content = ""
    for line in body.splitlines():
        if not line.startswith("data: "):
            continue
        payload = line[len("data: ") :]
        if payload == "[DONE]":
            break
        chunk = json.loads(payload)
        for choice in chunk.get("choices", []):
            content += choice.get("delta", {}).get("content", "")
    return content


async def test_phase3_golden_path(
    client: httpx.AsyncClient, voice_backends: dict[str, object]
) -> None:
    """Spoken-in to spoken-out through the three primitives (testing.md 8).

    The full Phase 3 server slice over the public HTTP surface:

    1. Create a project and a chat to hold the turn.
    2. Feed the bundled WAV clip to ``POST /v1/audio/transcriptions`` and assert the
       transcript matches the fixture's expected text and carries the duration
       decoded from the real audio.
    3. Flow that transcript through the text loop via ``POST /v1/chat/completions``
       streamed against the fake model, and reconstruct the reply from the SSE
       chunks.
    4. Synthesize the reply with ``POST /v1/audio/speech`` and assert the downlink
       is non-empty Ogg/Opus in the contracted format (audio.md section 3.2).
    5. Read the chat back and assert the user transcript and assistant reply
       persisted in order.
    """
    # 1. Create the project and chat that hold the turn.
    created_project = await client.post("/v1/projects", json={"name": "Home"})
    assert created_project.status_code == 201
    project_id = created_project.json()["id"]
    created_chat = await client.post("/v1/chats", json={"project_id": project_id})
    assert created_chat.status_code == 201
    chat_id = created_chat.json()["id"]
    routing = {"X-Sotto-Project-Id": project_id, "X-Sotto-Chat-Id": chat_id}

    # 2. Transcribe the bundled WAV clip through the STT service (multipart mode).
    wav_bytes = (_FIXTURES / _MANIFEST["audio"]).read_bytes()
    transcription = await client.post(
        "/v1/audio/transcriptions",
        files={"file": (_MANIFEST["audio"], wav_bytes, "audio/wav")},
        data={"model": "parakeet-tdt-0.6b-v2", "language": "en", "response_format": "verbose_json"},
        headers={"X-Sotto-Contract": "1"},
    )
    assert transcription.status_code == 200
    transcript_body = transcription.json()
    transcript = transcript_body["text"]
    # The transcript matches the fixture exactly: CI drives a deterministic
    # recognizer, so the documented tolerance collapses to an exact match here
    # (set_a_timer.json). The recognizer really decoded the clip, so the duration
    # is the WAV's own, not a canned value.
    assert transcript == _MANIFEST["expected_transcript"]
    assert transcript_body["model"] == "parakeet-tdt-0.6b-v2"
    assert transcript_body["duration"] == pytest.approx(_MANIFEST["duration_seconds"])

    # 3. Flow the transcript through the text loop, streamed as the voice loop does.
    async with client.stream(
        "POST",
        "/v1/chat/completions",
        json={
            "model": "sotto",
            "messages": [{"role": "user", "content": transcript}],
            "stream": True,
        },
        headers=routing,
    ) as response:
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("text/event-stream")
        stream_body = "".join([chunk async for chunk in response.aiter_text()])
    reply = _reconstruct_streamed_reply(stream_body)
    assert reply == FAKE_REPLY

    # 4. Synthesize the reply back to spoken audio in the contracted downlink format.
    async with client.stream(
        "POST",
        "/v1/audio/speech",
        json={
            "model": "kokoro",
            "input": reply,
            "response_format": "opus",
            "stream": True,
        },
        headers={"X-Sotto-Contract": "1"},
    ) as speech:
        assert speech.status_code == 200
        # Contracted downlink container: Ogg/Opus (audio.md section 3.2).
        assert speech.headers["content-type"] == "audio/ogg; codecs=opus"
        audio = b"".join([chunk async for chunk in speech.aiter_bytes()])
    # Non-empty audio, leading with the Ogg capture pattern and the Opus header.
    assert audio
    assert audio.startswith(b"OggS")
    assert b"OpusHead" in audio

    # 5. Read the persisted turn back: the spoken question and the spoken reply.
    messages = await client.get(f"/v1/chats/{chat_id}/messages")
    assert messages.status_code == 200
    persisted = [(m["role"], m["content"]) for m in messages.json()["items"]]
    assert persisted == [
        ("user", _MANIFEST["expected_transcript"]),
        ("assistant", FAKE_REPLY),
    ]


async def test_stt_service_rejects_a_non_wav_uplink(
    client: httpx.AsyncClient, voice_backends: dict[str, object]
) -> None:
    """A body that is not the fixture WAV is rejected, proving the clip is consumed.

    The fixture recognizer decodes the uplink rather than echoing a canned string,
    so a non-WAV body is terminal bad audio (audio.md section 5.2: 422). This is
    what makes the golden path's WAV genuinely load-bearing.
    """
    resp = await client.post(
        "/v1/audio/transcriptions",
        files={"file": ("not-audio.wav", b"this is not a wav clip", "audio/wav")},
        data={"model": "parakeet-tdt-0.6b-v2", "response_format": "verbose_json"},
        headers={"X-Sotto-Contract": "1"},
    )
    assert resp.status_code == 422
    assert resp.json()["error"]["code"] == "audio_undecodable"
