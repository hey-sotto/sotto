# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors

"""The transcription route streams a raw uplink body to the recognizer.

Audio.md section 12.2: the orchestrator passes the phone's chunked body through as it
arrives. These tests run a fake recognizer app under a local uvicorn on an ephemeral
port (never the real model) and drive the orchestrator's own ASGI app, so the claims
are about real sockets: the recognizer sees the first chunk before the phone body
closes, a slow recognizer limits how far the orchestrator reads ahead, and a phone
that disconnects mid-body cancels the upstream request.
"""

from __future__ import annotations

import asyncio
import logging
import tempfile
import threading
import time
from collections.abc import AsyncIterator, Callable, Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
import uvicorn
from starlette.applications import Starlette
from starlette.requests import ClientDisconnect, Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from orchestrator import audio_contract
from orchestrator.audio import get_stt_client
from orchestrator.main import app, get_model_client
from orchestrator.model.testing import FakeModelClient
from orchestrator.stt.backends.parakeet import ParakeetSttClient

_OPUS = "audio/ogg; codecs=opus"
_L16 = "audio/L16; rate=16000; channels=1"
_TEXT = "ZEBRAFINCH seven seven three one"
_AUDIO_MARK = b"AUDIOSENTINEL"


class FakeRecognizer:
    """A loopback stand-in for the recognizer service, run under uvicorn."""

    def __init__(
        self,
        *,
        status: int = 200,
        retry_after: str | None = None,
        per_chunk_delay: float = 0.0,
    ) -> None:
        self.status = status
        self.retry_after = retry_after
        self.per_chunk_delay = per_chunk_delay
        self.first_chunk = threading.Event()
        self.disconnected = threading.Event()
        self.finished = threading.Event()
        self.chunks = 0
        self.received = 0
        self.content_types: list[str] = []
        self.queries: list[dict[str, str]] = []
        self.port = 0
        self._server: uvicorn.Server | None = None
        self._thread: threading.Thread | None = None

    async def _transcribe(self, request: Request) -> Response:
        self.content_types.append(request.headers.get("content-type", ""))
        self.queries.append(dict(request.query_params))
        if self.status != 200:
            headers = {"Retry-After": self.retry_after} if self.retry_after else {}
            return JSONResponse(
                {"error": {"message": "no", "type": "service_unavailable", "code": "busy"}},
                status_code=self.status,
                headers=headers,
            )
        try:
            async for chunk in request.stream():
                if not chunk:
                    continue
                self.chunks += 1
                self.received += len(chunk)
                self.first_chunk.set()
                if self.per_chunk_delay:
                    await asyncio.sleep(self.per_chunk_delay)
        except ClientDisconnect:
            self.disconnected.set()
            return Response(status_code=499)
        self.finished.set()
        return JSONResponse(
            {
                "task": "transcribe",
                "language": "en",
                "duration": 2.0,
                "text": _TEXT,
                "segments": [],
                "model": "parakeet-tdt-0.6b-v2",
                "x_sotto": {"rtf": 0.03, "decode_ms": 49.0, "speculative": True},
            }
        )

    def start(self) -> None:
        async def health(_: Request) -> Response:
            return JSONResponse({"status": "ok", "model_loaded": True})

        fake = Starlette(
            routes=[
                Route("/v1/audio/transcriptions", self._transcribe, methods=["POST"]),
                Route("/health", health),
            ]
        )
        config = uvicorn.Config(
            fake, host="127.0.0.1", port=0, log_config=None, access_log=False, lifespan="off"
        )
        self._server = uvicorn.Server(config)
        self._thread = threading.Thread(target=self._server.run, daemon=True)
        self._thread.start()
        deadline = time.monotonic() + 10
        while not self._server.started:
            assert time.monotonic() < deadline, "fake recognizer did not start"
            time.sleep(0.01)
        self.port = self._server.servers[0].sockets[0].getsockname()[1]

    def stop(self) -> None:
        if self._server is not None:
            self._server.should_exit = True
        if self._thread is not None:
            self._thread.join(timeout=10)

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}"


@pytest.fixture
def recognizer_factory() -> Iterator[Callable[..., FakeRecognizer]]:
    started: list[FakeRecognizer] = []

    def make(**kwargs: Any) -> FakeRecognizer:
        fake = FakeRecognizer(**kwargs)
        fake.start()
        started.append(fake)
        return fake

    yield make
    for fake in started:
        fake.stop()


def _use(url: str) -> ParakeetSttClient:
    client = ParakeetSttClient(url, model="parakeet-tdt-0.6b-v2")
    app.dependency_overrides[get_stt_client] = lambda: client
    return client


@pytest.fixture(autouse=True)
def _clear_overrides() -> Iterator[None]:
    yield
    app.dependency_overrides.pop(get_stt_client, None)
    app.dependency_overrides.pop(get_model_client, None)


@pytest.fixture
async def phone() -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test", timeout=30) as ac:
        yield ac


async def _wait(event: threading.Event, seconds: float = 5.0) -> bool:
    return await asyncio.to_thread(event.wait, seconds)


def _assert_prompt_not_sent_upstream(
    caplog: pytest.LogCaptureFixture, fake: FakeRecognizer
) -> None:
    """The prompt is private biasing text: not in the upstream URL, so not in httpx's log.

    The phone-side test client logs its own URL, so only lines naming the recognizer count.
    """
    upstream = [r.getMessage() for r in caplog.records if fake.url in r.getMessage()]
    assert upstream, "the upstream request was not logged at all; the check proves nothing"
    assert all("PROMPTSENTINEL" not in line for line in upstream)
    assert all("prompt" not in query for query in fake.queries)


async def test_recognizer_sees_first_chunk_before_the_phone_body_closes(
    phone: httpx.AsyncClient, recognizer_factory: Callable[..., FakeRecognizer]
) -> None:
    fake = recognizer_factory()
    _use(fake.url)
    saw_first_before_close = False

    async def body() -> AsyncIterator[bytes]:
        nonlocal saw_first_before_close
        yield b"OggS" + _AUDIO_MARK
        saw_first_before_close = await _wait(fake.first_chunk)
        yield b"second"

    resp = await phone.post(
        "/v1/audio/transcriptions?response_format=verbose_json",
        content=body(),
        headers={"Content-Type": _OPUS},
    )

    assert saw_first_before_close, "the orchestrator buffered the body instead of streaming it"
    assert resp.status_code == 200
    assert resp.json()["text"] == _TEXT
    assert fake.content_types == [_OPUS]
    assert fake.received == len(b"OggS" + _AUDIO_MARK) + len(b"second")


async def test_l16_content_type_and_query_are_forwarded(
    phone: httpx.AsyncClient, recognizer_factory: Callable[..., FakeRecognizer]
) -> None:
    fake = recognizer_factory()
    _use(fake.url)

    resp = await phone.post(
        "/v1/audio/transcriptions?response_format=json&language=en",
        content=b"\x00\x01" * 3200,
        headers={"Content-Type": _L16},
    )

    assert resp.status_code == 200
    assert resp.json() == {"text": _TEXT}
    assert fake.content_types == [_L16]
    assert fake.queries[0]["response_format"] == "verbose_json"
    assert fake.queries[0]["language"] == "en"
    assert fake.queries[0]["model"] == "parakeet-tdt-0.6b-v2"


async def test_a_slow_recognizer_bounds_how_far_the_orchestrator_reads_ahead(
    phone: httpx.AsyncClient, recognizer_factory: Callable[..., FakeRecognizer]
) -> None:
    fake = recognizer_factory(per_chunk_delay=0.004)
    _use(fake.url)
    chunk = b"x" * 65536
    chunks_total = 400
    produced = 0
    max_ahead = 0

    async def body() -> AsyncIterator[bytes]:
        nonlocal produced, max_ahead
        for _ in range(chunks_total):
            produced += 1
            max_ahead = max(max_ahead, produced * len(chunk) - fake.received)
            yield chunk
            await asyncio.sleep(0)

    resp = await phone.post(
        "/v1/audio/transcriptions", content=body(), headers={"Content-Type": _OPUS}
    )

    assert resp.status_code == 200
    assert fake.received == chunks_total * len(chunk)
    # Socket buffers hold some bytes (several MB on Linux); a body buffered before it is
    # forwarded would put the whole 26 MB ahead of the recognizer.
    assert max_ahead < chunks_total * len(chunk) // 2, max_ahead


async def _drive_and_disconnect(first: bytes, done: threading.Event) -> None:
    """Call the orchestrator ASGI app directly: send one chunk, then disconnect."""
    sent_first = asyncio.Event()
    queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
    queue.put_nowait({"type": "http.request", "body": first, "more_body": True})
    sent_first.set()

    async def receive() -> dict[str, Any]:
        return await queue.get()

    async def send(_: dict[str, Any]) -> None:
        return None

    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "POST",
        "path": "/v1/audio/transcriptions",
        "raw_path": b"/v1/audio/transcriptions",
        "query_string": b"",
        "headers": [(b"content-type", _OPUS.encode()), (b"host", b"test")],
        "server": ("test", 80),
        "client": ("test", 1),
        "scheme": "http",
    }
    task = asyncio.create_task(app(scope, receive, send))  # type: ignore[arg-type]
    assert await _wait(done), "the recognizer never saw the first chunk"
    queue.put_nowait({"type": "http.disconnect"})
    await asyncio.wait_for(task, timeout=5)


async def test_phone_disconnect_mid_body_cancels_the_upstream_request(
    recognizer_factory: Callable[..., FakeRecognizer],
) -> None:
    fake = recognizer_factory()
    _use(fake.url)

    await _drive_and_disconnect(b"OggS" + _AUDIO_MARK, fake.first_chunk)

    assert await _wait(fake.disconnected), "the recognizer was never told the body was cut"
    assert not fake.finished.is_set()


async def test_upstream_503_returns_the_same_status_and_retry_after(
    phone: httpx.AsyncClient, recognizer_factory: Callable[..., FakeRecognizer]
) -> None:
    fake = recognizer_factory(status=503, retry_after="1")
    _use(fake.url)

    resp = await phone.post(
        "/v1/audio/transcriptions", content=b"OggS-body", headers={"Content-Type": _OPUS}
    )

    assert resp.status_code == 503
    assert resp.headers["retry-after"] == "1"
    assert resp.json()["error"]["code"] == "stt_model_unavailable"


async def test_recognizer_down_is_503_with_the_default_retry_after(
    phone: httpx.AsyncClient,
) -> None:
    _use("http://127.0.0.1:9")  # the discard port: nothing listens

    resp = await phone.post(
        "/v1/audio/transcriptions", content=b"OggS-body", headers={"Content-Type": _OPUS}
    )

    assert resp.status_code == 503
    assert resp.headers["retry-after"] == str(audio_contract.RETRY_AFTER_SECONDS)


async def test_upstream_rejection_of_the_audio_is_422(
    phone: httpx.AsyncClient, recognizer_factory: Callable[..., FakeRecognizer]
) -> None:
    fake = recognizer_factory(status=422)
    _use(fake.url)

    resp = await phone.post(
        "/v1/audio/transcriptions", content=b"junk", headers={"Content-Type": _OPUS}
    )

    assert resp.status_code == 422
    assert "retry-after" not in resp.headers


async def test_verbose_json_carries_recognizer_and_forward_timings(
    phone: httpx.AsyncClient, recognizer_factory: Callable[..., FakeRecognizer]
) -> None:
    fake = recognizer_factory()
    _use(fake.url)

    resp = await phone.post(
        "/v1/audio/transcriptions?response_format=verbose_json",
        content=b"OggS-body",
        headers={"Content-Type": _OPUS},
    )

    x_sotto = resp.json()["x_sotto"]
    assert x_sotto["rtf"] == 0.03
    assert x_sotto["decode_ms"] == 49.0
    assert x_sotto["speculative"] is True
    assert x_sotto["forward_ms"] > 0


async def test_streaming_off_buffers_and_sends_multipart(
    phone: httpx.AsyncClient,
    recognizer_factory: Callable[..., FakeRecognizer],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = recognizer_factory()
    _use(fake.url)
    monkeypatch.setenv("SOTTO_STT_STREAM", "0")

    resp = await phone.post(
        "/v1/audio/transcriptions", content=b"OggS-body", headers={"Content-Type": _OPUS}
    )

    assert resp.status_code == 200
    assert fake.content_types[0].startswith("multipart/form-data")


async def test_multipart_requests_stay_on_the_buffered_path(
    phone: httpx.AsyncClient, recognizer_factory: Callable[..., FakeRecognizer]
) -> None:
    fake = recognizer_factory()
    _use(fake.url)

    resp = await phone.post(
        "/v1/audio/transcriptions",
        files={"file": ("a.ogg", b"OggS-body", _OPUS)},
        data={"response_format": "json"},
    )

    assert resp.status_code == 200
    assert fake.content_types[0].startswith("multipart/form-data")


async def test_other_content_types_are_still_415(phone: httpx.AsyncClient) -> None:
    resp = await phone.post(
        "/v1/audio/transcriptions", content=b"RIFF", headers={"Content-Type": "audio/wav"}
    )

    assert resp.status_code == 415


async def test_no_audio_or_text_in_logs_and_no_file_is_written(
    phone: httpx.AsyncClient,
    recognizer_factory: Callable[..., FakeRecognizer],
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    fake = recognizer_factory()
    _use(fake.url)
    caplog.set_level(logging.DEBUG)
    monkeypatch.chdir(tmp_path)

    def refuse(*_: Any, **__: Any) -> None:
        raise AssertionError("the streaming path must not create a temp file")

    for name in ("TemporaryFile", "NamedTemporaryFile", "SpooledTemporaryFile", "mkstemp"):
        monkeypatch.setattr(tempfile, name, refuse)

    resp = await phone.post(
        "/v1/audio/transcriptions?response_format=verbose_json&prompt=PROMPTSENTINEL",
        content=b"OggS" + _AUDIO_MARK,
        headers={"Content-Type": _OPUS},
    )

    assert resp.status_code == 200
    assert _TEXT in resp.text
    assert "ZEBRAFINCH" not in caplog.text
    assert _AUDIO_MARK.decode() not in caplog.text
    _assert_prompt_not_sent_upstream(caplog, fake)
    assert list(tmp_path.iterdir()) == []


async def test_failed_stream_logs_no_payload(
    phone: httpx.AsyncClient,
    recognizer_factory: Callable[..., FakeRecognizer],
    caplog: pytest.LogCaptureFixture,
) -> None:
    fake = recognizer_factory(status=503, retry_after="1")
    _use(fake.url)
    caplog.set_level(logging.DEBUG)

    await phone.post(
        "/v1/audio/transcriptions?prompt=PROMPTSENTINEL",
        content=b"OggS" + _AUDIO_MARK,
        headers={"Content-Type": _OPUS},
    )

    assert _AUDIO_MARK.decode() not in caplog.text
    _assert_prompt_not_sent_upstream(caplog, fake)


async def test_ready_reports_stt_available_when_the_recognizer_is_healthy(
    phone: httpx.AsyncClient, recognizer_factory: Callable[..., FakeRecognizer]
) -> None:
    fake = recognizer_factory()
    _use(fake.url)
    app.dependency_overrides[get_model_client] = lambda: FakeModelClient(healthy=True)

    resp = await phone.get("/health/ready")

    assert resp.status_code == 200
    assert resp.json()["stt_available"] is True


async def test_ready_reports_stt_unavailable_when_the_recognizer_is_down(
    phone: httpx.AsyncClient,
) -> None:
    _use("http://127.0.0.1:9")
    app.dependency_overrides[get_model_client] = lambda: FakeModelClient(healthy=True)

    resp = await phone.get("/health/ready")

    assert resp.status_code == 200
    assert resp.json()["stt_available"] is False


async def test_ready_reports_stt_unavailable_when_streaming_is_off(
    phone: httpx.AsyncClient,
    recognizer_factory: Callable[..., FakeRecognizer],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = recognizer_factory()
    _use(fake.url)
    monkeypatch.setenv("SOTTO_STT_STREAM", "0")
    app.dependency_overrides[get_model_client] = lambda: FakeModelClient(healthy=True)

    resp = await phone.get("/health/ready")

    assert resp.json()["stt_available"] is False


async def test_the_health_probe_sends_no_audio_and_logs_no_text(
    phone: httpx.AsyncClient,
    recognizer_factory: Callable[..., FakeRecognizer],
    caplog: pytest.LogCaptureFixture,
) -> None:
    fake = recognizer_factory()
    _use(fake.url)
    app.dependency_overrides[get_model_client] = lambda: FakeModelClient(healthy=True)
    caplog.set_level(logging.DEBUG)

    await phone.get("/health/ready")

    assert fake.content_types == []
    assert "ZEBRAFINCH" not in caplog.text


async def test_streamed_uplink_leaks_no_query_value_through_any_logger(
    recognizer_factory: Callable[..., FakeRecognizer],
    capfd: pytest.CaptureFixture[str],
) -> None:
    """A distinctive ``model`` and ``language`` never reach a log line or the console.

    The STT client sends its parameters in the query string, and httpx logs the request
    URL. With every library logger forced to DEBUG and a handler on the root logger, no
    captured record, stdout or stderr line may carry either value.
    """
    fake = recognizer_factory()
    marker = "queryleak-9c41e2"
    names = ("", "httpx", "httpcore", "uvicorn", "orchestrator")
    saved = {n: (logging.getLogger(n).level, logging.getLogger(n).propagate) for n in names}
    records: list[logging.LogRecord] = []

    class Capture(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            records.append(record)

    handler = Capture(logging.DEBUG)
    logging.getLogger().addHandler(handler)
    for n in names:
        logging.getLogger(n).setLevel(logging.DEBUG)
        if n:
            logging.getLogger(n).propagate = True

    async def body() -> AsyncIterator[bytes]:
        yield b"OggS" + _AUDIO_MARK

    try:
        client = ParakeetSttClient(fake.url, model="parakeet-tdt-0.6b-v2")
        try:
            await client.transcribe_stream(
                body(), content_type=_OPUS, model=f"model-{marker}", language=f"lang-{marker}"
            )
        finally:
            await client.aclose()
    finally:
        logging.getLogger().removeHandler(handler)
        for n, (level, propagate) in saved.items():
            logging.getLogger(n).setLevel(level)
            logging.getLogger(n).propagate = propagate

    # The request really carried the values, so the absence below proves something.
    assert fake.queries[0]["language"] == f"lang-{marker}"
    upstream = [r for r in records if r.name.startswith(("httpx", "httpcore"))]
    assert upstream, "no httpx or httpcore record was captured; the check proves nothing"
    lines = [r.getMessage() for r in records]
    assert not [line for line in lines if marker in line]
    out = capfd.readouterr()
    assert marker not in out.out + out.err
