# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors

"""The loopback HTTP service: POST /v1/audio/transcriptions and GET /health.

Privacy invariants (docs/specs/audio.md 12.9): audio and text live in memory only. Nothing
here opens a file, and the only log lines are counts, durations and timings. The request
body is consumed as a stream so the speculative decode of 12.3 can run before it closes.
"""

from __future__ import annotations

import asyncio
import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, PlainTextResponse, Response
from starlette.requests import ClientDisconnect

from recognizer.config import Settings
from recognizer.engine import Engine, SherpaEngine
from recognizer.opus import LibopusUnavailable, get_libopus
from recognizer.utterance import AudioTooLong, BadAudio, Kind, Snapshot, Utterance

log = logging.getLogger("recognizer")

_FORMATS = {"json", "verbose_json", "text"}


def _error(status: int, code: str, message: str, retry_after: int | None = None) -> JSONResponse:
    headers = {"Retry-After": str(retry_after)} if retry_after is not None else None
    if status == 503:
        kind = "service_unavailable"
    elif status >= 500:
        kind = "server_error"
    else:
        kind = "invalid_request_error"
    body = {"error": {"message": message, "type": kind, "code": code}}
    return JSONResponse(body, status_code=status, headers=headers)


def parse_content_type(value: str) -> Kind | None:
    """Map a request Content-Type to a body kind, or None when it is not accepted."""
    parts = [p.strip() for p in value.split(";")]
    media = parts[0].lower()
    params: dict[str, str] = {}
    for p in parts[1:]:
        k, _, v = p.partition("=")
        params[k.strip().lower()] = v.strip().strip('"')
    if media == "audio/ogg":
        return "opus" if params.get("codecs", "").lower() == "opus" else None
    if media == "audio/l16":
        ok = params.get("rate") == "16000" and params.get("channels", "1") == "1"
        return "l16" if ok else None
    return None


@dataclass
class Service:
    """Shared mutable state: the engine, the single worker and the admission counter."""

    settings: Settings
    engine: Engine
    executor: ThreadPoolExecutor = field(
        default_factory=lambda: ThreadPoolExecutor(max_workers=1, thread_name_prefix="decode")
    )
    inflight: int = 0
    opus_ready: bool = True

    async def decode(
        self, snap: Snapshot, dropped: threading.Event | None = None
    ) -> tuple[str, float]:
        """Run one decode on the single worker thread. Returns (text, decode_ms)."""
        loop = asyncio.get_running_loop()

        dropped = dropped or threading.Event()

        def run() -> tuple[str, float]:
            if dropped.is_set():
                raise asyncio.CancelledError  # cancelled while queued: never touch the engine
            started = time.perf_counter()
            text = self.engine.transcribe(snap.samples, snap.rate)
            return text, (time.perf_counter() - started) * 1000.0

        try:
            return await loop.run_in_executor(self.executor, run)
        except asyncio.CancelledError:
            # A job already running cannot be interrupted; a queued one sees this flag.
            dropped.set()
            raise


def create_app(settings: Settings | None = None, engine: Engine | None = None) -> FastAPI:
    """Build the app. Without an injected engine the Parakeet model loads at startup."""
    settings = settings or Settings.from_env()
    sherpa: SherpaEngine | None = None
    if engine is None:
        if settings.model_dir is None:
            raise ValueError("SOTTO_RECOGNIZER_MODEL_DIR is not set")
        sherpa = SherpaEngine(settings.model_dir, settings.threads)
        engine = sherpa
    service = Service(settings, engine)
    try:
        get_libopus()
    except LibopusUnavailable as exc:
        service.opus_ready = False
        # The message names the setting and where it looked, never payload.
        log.error("%s; /health and opus requests answer 503 until it is fixed", exc)

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        loader = None
        if sherpa is not None:
            loop = asyncio.get_running_loop()

            async def load() -> None:
                try:
                    started = time.perf_counter()
                    await loop.run_in_executor(service.executor, sherpa.load)
                    log.info("model loaded in %.2fs", time.perf_counter() - started)
                except Exception:
                    log.error("model failed to load; the service stays unavailable")

            loader = asyncio.create_task(load())
        yield
        if loader is not None:
            loader.cancel()
        service.executor.shutdown(wait=False, cancel_futures=True)

    app = FastAPI(title="sotto recognizer", lifespan=lifespan)
    app.state.service = service

    @app.get("/health")
    async def health() -> JSONResponse:
        loaded = bool(service.engine.loaded)
        status = "ok" if loaded else "loading"
        if not service.opus_ready:
            status = "libopus_unavailable"
        ok = loaded and service.opus_ready
        return JSONResponse(
            {"status": status, "model_loaded": loaded}, status_code=200 if ok else 503
        )

    @app.post("/v1/audio/transcriptions")
    async def transcribe(request: Request) -> Response:
        kind = parse_content_type(request.headers.get("content-type", ""))
        if kind is None:
            return _error(415, "unsupported_media_type", "unsupported audio content type")
        fmt = request.query_params.get("response_format", "json")
        if fmt not in _FORMATS:
            return _error(400, "invalid_response_format", "unsupported response_format")
        if kind == "opus" and not service.opus_ready:
            return _error(
                503, "libopus_unavailable", "libopus is not available", settings.load_retry_after_s
            )
        if not service.engine.loaded:
            return _error(
                503, "model_not_loaded", "the model is not loaded", settings.load_retry_after_s
            )
        if service.inflight >= settings.queue_depth:
            return _error(503, "busy", "the recognizer is busy", settings.retry_after_s)
        service.inflight += 1
        try:
            return await _handle(request, service, kind, fmt)
        finally:
            service.inflight -= 1

    return app


async def _handle(request: Request, service: Service, kind: Kind, fmt: str) -> Response:
    s = service.settings
    utt = Utterance(kind, s)
    started = time.monotonic()
    spec: tuple[Snapshot, asyncio.Task[tuple[str, float]], threading.Event] | None = None
    last_speech = started
    epoch = 0
    stream = request.stream().__aiter__()
    nxt: asyncio.Future[bytes] | None = None
    nbytes = 0

    def drop_spec() -> None:
        # Set the flag first: the worker may pick the job up before the cancel is delivered.
        if spec is not None and not spec[1].done():
            spec[2].set()
            spec[1].cancel()

    def start_spec(snap: Snapshot) -> None:
        nonlocal spec
        drop_spec()
        dropped = threading.Event()
        spec = (snap, asyncio.ensure_future(service.decode(snap, dropped)), dropped)

    body_closed = False
    try:
        while True:
            if nxt is None:
                nxt = asyncio.ensure_future(stream.__anext__())
            timeout = None
            if utt.speech_seen and (spec is None or not utt.cache_valid(spec[0])):
                timeout = max(0.0, s.speculative_gap_ms / 1000.0 - (time.monotonic() - last_speech))
            done, _ = await asyncio.wait({nxt}, timeout=timeout)
            if not done:
                snap = utt.speculate_now()
                if snap is not None:
                    start_spec(snap)
                continue
            try:
                chunk = nxt.result()
            except StopAsyncIteration:
                body_closed = True
                break
            nxt = None
            nbytes += len(chunk)
            utt.feed(chunk)
            if utt.epoch != epoch:
                epoch = utt.epoch
                last_speech = time.monotonic()
            for snap in utt.take_snapshots():
                start_spec(snap)
    except ClientDisconnect:
        log.info("client disconnected; buffer freed without decoding bytes=%d", nbytes)
        return Response(status_code=499)
    except BadAudio:
        return _error(422, "undecodable_audio", "the audio could not be decoded")
    except AudioTooLong:
        log.info("rejected: audio over the cap bytes=%d", nbytes)
        return _error(413, "audio_too_long", "the audio exceeds the 30 s cap")
    finally:
        if nxt is not None and not nxt.done():
            nxt.cancel()
        # Any exit before the body closed (disconnect, 422, 413, cancellation) drops the
        # speculative decode: a queued one never runs, a running one is not awaited.
        if not body_closed:
            drop_spec()

    try:
        full = utt.full()
        if full.duration_ms < s.min_audio_ms:
            return _error(422, "audio_too_short", "the audio is too short")
        speculative = spec is not None and utt.cache_valid(spec[0])
        text: str | None = None
        decode_ms = 0.0
        if speculative and spec is not None:
            try:
                text, decode_ms = await spec[1]
            except Exception:
                speculative = False
        else:
            drop_spec()
        if text is None:
            text, decode_ms = await service.decode(full)
    except asyncio.CancelledError:
        drop_spec()
        raise
    except Exception:
        log.error("decode failed")
        return _error(500, "decode_failed", "the recognizer failed")

    duration = full.duration_ms / 1000.0
    log.info(
        "transcribed kind=%s bytes=%d audio_ms=%d decode_ms=%d speculative=%s chars=%d",
        kind,
        nbytes,
        round(full.duration_ms),
        round(decode_ms),
        speculative,
        len(text),
    )
    return _render(fmt, text, duration, decode_ms, speculative, service.settings.model_tag)


def _render(
    fmt: str, text: str, duration: float, decode_ms: float, speculative: bool, model: str
) -> Response:
    if fmt == "text":
        return PlainTextResponse(text)
    if fmt == "json":
        return JSONResponse({"text": text})
    segments: list[dict[str, Any]] = []
    if text:
        segments.append(
            {
                "id": 0,
                "seek": 0,
                "start": 0.0,
                "end": round(duration, 3),
                "text": text,
                "avg_logprob": 0.0,
                "no_speech_prob": 0.0,
                "compression_ratio": 0.0,
            }
        )
    return JSONResponse(
        {
            "task": "transcribe",
            "language": "en",
            "duration": round(duration, 3),
            "text": text,
            "segments": segments,
            "model": model,
            "x_sotto": {
                "rtf": round(decode_ms / 1000.0 / duration, 4) if duration > 0 else None,
                "decode_ms": round(decode_ms),
                "speculative": speculative,
            },
        }
    )
