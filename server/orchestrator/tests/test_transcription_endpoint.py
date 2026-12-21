# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors

"""Tests for POST /v1/audio/transcriptions (audio.md section 5).

The endpoint is exercised against the ASGI app with the STT client dependency
overridden by an in-process scripted fake, so no live Parakeet server or audio
decode is needed. These assert the request modes, the response formats, and the
error codes the audio contract specifies.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Iterator

import httpx
import pytest

from orchestrator.audio import get_stt_client
from orchestrator.main import app
from orchestrator.stt.testing import ScriptedSttClient
from orchestrator.stt.types import Transcript, TranscriptSegment

_OPUS = "audio/ogg; codecs=opus"


def _sample() -> Transcript:
    return Transcript(
        text="set a timer for ten minutes",
        language="en",
        duration=2.34,
        segments=[
            TranscriptSegment(
                id=0, seek=0, start=0.18, end=2.34, text="set a timer for ten minutes"
            )
        ],
        model="parakeet-tdt-0.6b-v2-resolved",
        rtf=0.06,
        decode_ms=142.0,
    )


@pytest.fixture
def scripted() -> Iterator[ScriptedSttClient]:
    """Override the endpoint's STT client with a scripted fake for the test."""
    fake = ScriptedSttClient([_sample()])
    app.dependency_overrides[get_stt_client] = lambda: fake
    yield fake
    app.dependency_overrides.pop(get_stt_client, None)


@pytest.fixture
async def client() -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as ac:
        yield ac


async def test_streaming_verbose_json_returns_full_shape(
    client: httpx.AsyncClient, scripted: ScriptedSttClient
) -> None:
    resp = await client.post(
        "/v1/audio/transcriptions?response_format=verbose_json",
        content=b"OggS-fake-opus",
        headers={"Content-Type": _OPUS},
    )

    assert resp.status_code == 200
    body = resp.json()
    assert body["task"] == "transcribe"
    assert body["text"] == "set a timer for ten minutes"
    assert body["language"] == "en"
    assert body["duration"] == 2.34
    assert body["model"] == "parakeet-tdt-0.6b-v2-resolved"
    assert body["segments"][0]["start"] == 0.18
    assert body["x_sotto"]["rtf"] == 0.06
    # The uplink was handed to the STT client as the raw opus bytes.
    assert scripted.calls[0].audio == b"OggS-fake-opus"
    assert scripted.calls[0].content_type == _OPUS


async def test_default_json_format_returns_text_only(
    client: httpx.AsyncClient, scripted: ScriptedSttClient
) -> None:
    resp = await client.post(
        "/v1/audio/transcriptions",
        content=b"OggS-fake-opus",
        headers={"Content-Type": _OPUS},
    )

    assert resp.status_code == 200
    assert resp.json() == {"text": "set a timer for ten minutes"}


async def test_text_format_returns_plain_text(
    client: httpx.AsyncClient, scripted: ScriptedSttClient
) -> None:
    resp = await client.post(
        "/v1/audio/transcriptions?response_format=text",
        content=b"OggS-fake-opus",
        headers={"Content-Type": _OPUS},
    )

    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("text/plain")
    assert resp.text == "set a timer for ten minutes"


async def test_query_params_reach_the_stt_client(
    client: httpx.AsyncClient, scripted: ScriptedSttClient
) -> None:
    await client.post(
        "/v1/audio/transcriptions?model=parakeet-tdt-0.6b-v2&language=fr&prompt=Kubernetes&temperature=0.2",
        content=b"OggS-fake-opus",
        headers={"Content-Type": _OPUS},
    )

    call = scripted.calls[0]
    assert call.model == "parakeet-tdt-0.6b-v2"
    assert call.language == "fr"
    assert call.prompt == "Kubernetes"
    assert call.temperature == 0.2


async def test_multipart_mode_reads_the_file_field(
    client: httpx.AsyncClient, scripted: ScriptedSttClient
) -> None:
    resp = await client.post(
        "/v1/audio/transcriptions",
        files={"file": ("clip.ogg", b"OggS-multipart-bytes", _OPUS)},
        data={"model": "parakeet-tdt-0.6b-v2", "language": "en", "response_format": "verbose_json"},
    )

    assert resp.status_code == 200
    assert scripted.calls[0].audio == b"OggS-multipart-bytes"
    assert scripted.calls[0].model == "parakeet-tdt-0.6b-v2"


async def test_wrong_uplink_content_type_yields_415(
    client: httpx.AsyncClient, scripted: ScriptedSttClient
) -> None:
    resp = await client.post(
        "/v1/audio/transcriptions",
        content=b"RIFFwav",
        headers={"Content-Type": "audio/wav"},
    )

    assert resp.status_code == 415
    assert resp.json()["error"]["code"] == "unsupported_uplink_format"
    assert not scripted.calls


async def test_empty_body_yields_422(
    client: httpx.AsyncClient, scripted: ScriptedSttClient
) -> None:
    resp = await client.post(
        "/v1/audio/transcriptions",
        content=b"",
        headers={"Content-Type": _OPUS},
    )

    assert resp.status_code == 422
    assert resp.json()["error"]["code"] == "audio_undecodable"
    assert not scripted.calls


async def test_backend_unavailable_yields_503_with_retry_after(
    client: httpx.AsyncClient,
) -> None:
    fake = ScriptedSttClient(unavailable=True)
    app.dependency_overrides[get_stt_client] = lambda: fake
    try:
        resp = await client.post(
            "/v1/audio/transcriptions",
            content=b"OggS-fake-opus",
            headers={"Content-Type": _OPUS},
        )
    finally:
        app.dependency_overrides.pop(get_stt_client, None)

    assert resp.status_code == 503
    assert resp.headers.get("retry-after") is not None
    assert resp.json()["error"]["code"] == "stt_model_unavailable"


async def test_backend_bad_audio_yields_422_not_503(client: httpx.AsyncClient) -> None:
    # A recognizer that rejects the utterance as undecodable is terminal: the
    # endpoint must answer 422 (not 503 Retry-After) so the client does not retry
    # the same unparseable audio forever (audio.md section 5.2).
    fake = ScriptedSttClient(bad_audio=True)
    app.dependency_overrides[get_stt_client] = lambda: fake
    try:
        resp = await client.post(
            "/v1/audio/transcriptions",
            content=b"OggS-fake-opus",
            headers={"Content-Type": _OPUS},
        )
    finally:
        app.dependency_overrides.pop(get_stt_client, None)

    assert resp.status_code == 422
    assert "retry-after" not in resp.headers
    assert resp.json()["error"]["code"] == "audio_undecodable"


async def test_unsupported_contract_version_yields_426(
    client: httpx.AsyncClient, scripted: ScriptedSttClient
) -> None:
    resp = await client.post(
        "/v1/audio/transcriptions",
        content=b"OggS-fake-opus",
        headers={"Content-Type": _OPUS, "X-Sotto-Contract": "2"},
    )

    assert resp.status_code == 426
    assert not scripted.calls


async def test_success_echoes_contract_version_header(
    client: httpx.AsyncClient, scripted: ScriptedSttClient
) -> None:
    resp = await client.post(
        "/v1/audio/transcriptions",
        content=b"OggS-fake-opus",
        headers={"Content-Type": _OPUS, "X-Sotto-Contract": "1"},
    )

    assert resp.status_code == 200
    assert resp.headers.get("x-sotto-contract") == "1"


async def test_invalid_response_format_yields_422(
    client: httpx.AsyncClient, scripted: ScriptedSttClient
) -> None:
    resp = await client.post(
        "/v1/audio/transcriptions?response_format=srt",
        content=b"OggS-fake-opus",
        headers={"Content-Type": _OPUS},
    )

    assert resp.status_code == 422
    assert not scripted.calls
