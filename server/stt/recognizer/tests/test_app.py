# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors

import asyncio
import threading

import httpx
import numpy as np

from recognizer.app import create_app
from recognizer.config import Settings

from .conftest import HEAD, OGG, SPEECH, URL, FakeEngine, chunks, ogg_utterance, timed
from .oggtools import OggBuilder


async def test_opus_body_returns_openai_verbose_json(client, engine):
    r = await client.post(
        URL + "?response_format=verbose_json&model=anything&language=en",
        content=chunks(ogg_utterance()),
        headers=OGG,
    )
    assert r.status_code == 200
    body = r.json()
    assert body["task"] == "transcribe"
    assert body["text"] == engine.text
    assert body["model"] == "parakeet-tdt-0.6b-v2"
    assert body["language"] == "en"
    assert body["duration"] > 0.5
    assert body["segments"][0]["text"] == engine.text
    assert body["x_sotto"]["decode_ms"] >= 0
    assert len(engine.calls) == 1 and engine.calls[0][1] == 48000


async def test_json_and_text_formats(client, engine):
    r = await client.post(
        URL + "?response_format=json", content=chunks(ogg_utterance()), headers=OGG
    )
    assert r.json() == {"text": engine.text}
    r = await client.post(
        URL + "?response_format=text", content=chunks(ogg_utterance()), headers=OGG
    )
    assert r.headers["content-type"].startswith("text/plain") and r.text == engine.text


async def test_unknown_response_format_is_400(client):
    r = await client.post(
        URL + "?response_format=srt", content=chunks(ogg_utterance()), headers=OGG
    )
    assert r.status_code == 400


async def test_l16_body_is_accepted(client, engine):
    pcm = (np.sin(np.arange(16000) / 5) * 8000).astype(">i2").tobytes()
    r = await client.post(
        URL,
        content=chunks(pcm, 1000),
        headers={"content-type": "audio/L16; rate=16000; channels=1"},
    )
    assert r.status_code == 200
    assert engine.calls[0] == (16000, 16000)


async def test_other_content_types_are_415(client):
    for ct in (
        "audio/wav",
        "multipart/form-data; boundary=x",
        "audio/L16; rate=48000; channels=1",
        "audio/L16; rate=16000; channels=2",
        "application/json",
        "",
    ):
        r = await client.post(URL, content=b"x", headers={"content-type": ct})
        assert r.status_code == 415, ct


async def test_too_short_is_422(client):
    r = await client.post(URL, content=b"", headers=OGG)
    assert r.status_code == 422
    b = OggBuilder(HEAD)
    b.page(SPEECH[:2])
    r = await client.post(URL, content=chunks(b.bytes()), headers=OGG)
    assert r.status_code == 422


async def test_garbage_is_422(client):
    r = await client.post(URL, content=chunks(b"RIFF" + bytes(500)), headers=OGG)
    assert r.status_code == 422


async def test_audio_over_cap_is_413(client, engine):
    b = OggBuilder(HEAD)
    b.page(SPEECH[:10])
    b.page(SPEECH[10:20], gap_samples=31 * 48000)
    r = await client.post(URL, content=chunks(b.bytes()), headers=OGG)
    assert r.status_code == 413
    assert r.json()["error"]["code"] == "audio_too_long"
    assert engine.calls == []


async def test_model_not_loaded_is_503_with_retry_after(settings):
    import httpx

    from recognizer.app import create_app

    app = create_app(settings, FakeEngine(loaded=False))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://r") as c:
        r = await c.post(URL, content=chunks(ogg_utterance()), headers=OGG)
        assert r.status_code == 503 and "retry-after" in r.headers
        h = await c.get("/health")
        assert h.status_code == 503 and h.json() == {"status": "loading", "model_loaded": False}


async def test_health_when_loaded(client):
    r = await client.get("/health")
    assert r.status_code == 200
    assert r.json() == {"status": "ok", "model_loaded": True}


async def test_third_concurrent_request_gets_503(client, engine):
    import threading

    engine.gate = threading.Event()
    first = asyncio.create_task(client.post(URL, content=chunks(ogg_utterance()), headers=OGG))
    await asyncio.get_running_loop().run_in_executor(None, engine.entered.wait, 5)
    second = asyncio.create_task(client.post(URL, content=chunks(ogg_utterance()), headers=OGG))
    await asyncio.sleep(0.2)
    third = await client.post(URL, content=chunks(ogg_utterance()), headers=OGG)
    assert third.status_code == 503 and third.headers["retry-after"] == "1"
    engine.gate.set()
    assert (await first).status_code == 200
    assert (await second).status_code == 200
    assert len(engine.calls) == 2


async def test_slot_is_released_after_each_request(client):
    for _ in range(4):
        r = await client.post(URL, content=chunks(ogg_utterance()), headers=OGG)
        assert r.status_code == 200


async def test_speculative_cache_is_returned_when_body_closes_in_the_gap(client, engine):
    # Speech, then a real 0.45 s wait before the body closes: the wall-clock rule decodes
    # once during the wait and the close returns that cache without a second decode.
    data = ogg_utterance()
    r = await client.post(
        URL + "?response_format=verbose_json", content=timed([(data, 0.45)]), headers=OGG
    )
    assert r.status_code == 200
    assert len(engine.calls) == 1
    assert r.json()["x_sotto"]["speculative"] is True


async def test_speech_resuming_after_the_gap_decodes_the_full_buffer(client, engine):
    first = ogg_utterance(20)
    second = OggBuilder(HEAD)
    second.page(SPEECH[20:25])
    r = await client.post(
        URL + "?response_format=verbose_json",
        content=timed([(first, 0.45), (_continue(first, 20, 20, 25), 0.0)]),
        headers=OGG,
    )
    assert r.status_code == 200
    assert len(engine.calls) == 2
    assert r.json()["x_sotto"]["speculative"] is False
    # the final decode saw more audio than the speculative one
    assert engine.calls[1][0] > engine.calls[0][0]


def _continue(prefix: bytes, already: int, start: int, stop: int) -> bytes:
    """Bytes of one more page that continue ``prefix`` (a builder replay)."""
    b = OggBuilder(HEAD)
    for i in range(0, already, 5):
        b.page(SPEECH[i : i + 5])
    before = len(b.bytes())
    b.page(SPEECH[start:stop])
    return b.bytes()[before:]


async def test_short_pause_does_not_speculate(client, engine):
    data = ogg_utterance(20)
    r = await client.post(
        URL, content=timed([(data, 0.1), (_continue(data, 20, 20, 25), 0.0)]), headers=OGG
    )
    assert r.status_code == 200
    assert len(engine.calls) == 1


async def test_client_disconnect_mid_body_frees_buffer_without_decoding(app, engine):
    data = ogg_utterance()
    sent = False

    async def receive():
        nonlocal sent
        if not sent:
            sent = True
            return {"type": "http.request", "body": data[:3000], "more_body": True}
        return {"type": "http.disconnect"}

    out = []

    async def send(msg):
        out.append(msg)

    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "POST",
        "path": URL,
        "raw_path": URL.encode(),
        "query_string": b"",
        "headers": [(b"content-type", b"audio/ogg; codecs=opus")],
        "client": ("127.0.0.1", 1),
        "server": ("127.0.0.1", 8001),
    }
    await app(scope, receive, send)
    assert engine.calls == []
    assert app.state.service.inflight == 0
    assert not any(m.get("status") == 200 for m in out)


async def test_oversize_does_not_leak_a_slot(client, app):
    b = OggBuilder(HEAD)
    b.page(SPEECH[:10])
    b.page(SPEECH[10:20], gap_samples=31 * 48000)
    await client.post(URL, content=chunks(b.bytes()), headers=OGG)
    assert app.state.service.inflight == 0


async def test_settings_from_env_defaults_and_overrides():
    s = Settings.from_env({})
    assert (s.port, s.threads, s.queue_depth, s.speculative_gap_ms, s.max_audio_s) == (
        8001,
        4,
        2,
        300,
        30.0,
    )
    s = Settings.from_env({"SOTTO_RECOGNIZER_MODEL_DIR": "/m", "SOTTO_RECOGNIZER_THREADS": "2"})
    assert s.threads == 2 and str(s.model_dir) == "/m"


async def _asgi_request(app, parts, *, disconnect: bool):
    """Drive the app by hand: send (chunk, wait_after) parts, then close or disconnect."""
    queue = list(parts)
    out: list[dict] = []
    owed = 0.0

    async def receive():
        nonlocal owed
        if owed:
            await asyncio.sleep(owed)
            owed = 0.0
        if queue:
            data, owed = queue.pop(0)
            return {"type": "http.request", "body": data, "more_body": True}
        if disconnect:
            return {"type": "http.disconnect"}
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(msg):
        out.append(msg)

    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "POST",
        "path": URL,
        "raw_path": URL.encode(),
        "query_string": b"",
        "headers": [(b"content-type", b"audio/ogg; codecs=opus")],
        "client": ("127.0.0.1", 1),
        "server": ("127.0.0.1", 8001),
    }
    await app(scope, receive, send)
    return out


async def _speculative_decode_is_dropped(app, engine, parts, *, disconnect: bool):
    """Hold the worker with request X, let Y queue a speculative decode, end Y, release X."""
    transport = httpx.ASGITransport(app=app)
    engine.gate = threading.Event()
    async with httpx.AsyncClient(transport=transport, base_url="http://r") as c:
        first = asyncio.create_task(c.post(URL, content=chunks(ogg_utterance()), headers=OGG))
        await asyncio.get_running_loop().run_in_executor(None, engine.entered.wait, 5)
        out = await _asgi_request(app, parts, disconnect=disconnect)
        engine.gate.set()
        assert (await first).status_code == 200
    await asyncio.sleep(0.1)
    # only X reached the engine: Y's queued speculative decode was dropped, not run
    assert len(engine.calls) == 1
    assert app.state.service.inflight == 0
    return out


async def test_disconnect_after_speculative_start_drops_the_queued_decode(app, engine):
    # Y streams speech and pauses past the 300 ms gap, so a speculative decode queues
    # behind X on the single worker, then Y disconnects. The decode must never run.
    await _speculative_decode_is_dropped(app, engine, [(ogg_utterance(), 0.45)], disconnect=True)


async def test_413_after_speculative_start_drops_the_queued_decode(app, engine):
    data = ogg_utterance()
    over = OggBuilder(HEAD)
    for i in range(0, 40, 5):
        over.page(SPEECH[i : i + 5])
    before = len(over.bytes())
    over.page(SPEECH[:5], gap_samples=31 * 48000)
    out = await _speculative_decode_is_dropped(
        app, engine, [(data, 0.45), (over.bytes()[before:], 0.0)], disconnect=False
    )
    assert any(m.get("status") == 413 for m in out)


async def test_error_types_follow_the_orchestrator_table(settings):
    from recognizer.app import create_app

    app = create_app(settings, FakeEngine(loaded=False))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://r") as c:
        r = await c.post(URL, content=chunks(ogg_utterance()), headers=OGG)
        bad = await c.post(URL + "?response_format=xml", content=b"", headers=OGG)
    assert r.status_code == 503 and r.json()["error"]["type"] == "service_unavailable"
    assert bad.status_code == 400 and bad.json()["error"]["type"] == "invalid_request_error"


async def test_health_and_opus_requests_are_503_when_libopus_is_missing(monkeypatch, engine):
    from recognizer import opus

    monkeypatch.setenv("SOTTO_RECOGNIZER_LIBOPUS", "/nonexistent/libopus.dylib")
    opus.get_libopus.cache_clear()
    try:
        app = create_app(Settings(), engine)
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://recognizer") as c:
            h = await c.get("/health")
            assert h.status_code == 503
            assert h.json() == {"status": "libopus_unavailable", "model_loaded": True}
            r = await c.post(URL, content=chunks(ogg_utterance()), headers=OGG)
            assert r.status_code == 503
            assert r.json()["error"]["code"] == "libopus_unavailable"
            assert engine.calls == []
    finally:
        monkeypatch.undo()
        opus.get_libopus.cache_clear()
