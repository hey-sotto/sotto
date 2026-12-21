# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors

"""Shared OpenAI-compatible transcription backend.

Both recognizers sotto ships (the Mac recognizer service running Parakeet TDT 0.6B
v2 on the CPU through sherpa-onnx, and whisper.cpp in the Linux container path and
as the multilingual fallback) expose the same OpenAI transcription shape: a
``POST /v1/audio/transcriptions`` returning ``verbose_json`` plus a ``GET /health``
probe (server/stt/README.md, docs/specs/audio.md section 5). whisper.cpp takes a
multipart body; the Mac recognizer takes only a raw streamed body, which
:meth:`OpenAiTranscriptionSttClient.transcribe_stream` sends (audio.md section
12.2). The two backends are thin subclasses that differ only in the name they log.

The orchestrator never loads a model in-process: it forwards the complete
utterance to the recognizer over HTTP and normalizes the reply. CI exercises this
only through a mocked transport; a live run against a real recognizer is a
hardware-backed, self-hosted concern.
"""

from __future__ import annotations

import logging
import time
from collections.abc import AsyncIterator
from types import TracebackType
from typing import Any

import httpx

from orchestrator.stt.types import (
    SttBadAudioError,
    SttUnavailableError,
    TranscribeRequest,
    Transcript,
    TranscriptSegment,
)


class _StripQueryFilter(logging.Filter):
    """Drop the query string from any URL httpx puts in its request log line.

    The client sends ``model`` and ``language`` in the query (audio.md 5.1), and httpx
    logs the full URL at INFO. The values are client-supplied, so the log keeps the path only.
    """

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.args, tuple):
            record.args = tuple(
                a.copy_with(query=None, fragment=None) if isinstance(a, httpx.URL) else a
                for a in record.args
            )
        return True


# Added once at import: the filter is idempotent and applies to every httpx client in the process.
if not any(isinstance(f, _StripQueryFilter) for f in logging.getLogger("httpx").filters):
    logging.getLogger("httpx").addFilter(_StripQueryFilter())

_TRANSCRIBE_PATH = "/v1/audio/transcriptions"
_HEALTH_PATH = "/health"

# Backend statuses that mean "the audio was decoded and rejected" (undecodable or
# too short), as opposed to a transient outage. These are terminal and map to the
# endpoint's 422; every other failure maps to the retryable 503 (audio.md 5.2).
_BAD_AUDIO_STATUSES = frozenset({400, 413, 415, 422})

# Batch recognition of a short utterance is quick, but a cold model load on the
# first request can take a while, so the read timeout is generous. Injected
# clients (tests) keep their own timeout.
_DEFAULT_TIMEOUT = httpx.Timeout(120.0, connect=10.0)


def _retry_after(response: httpx.Response) -> int | None:
    """Return the reply's ``Retry-After`` as whole seconds, or None when absent."""
    raw = response.headers.get("retry-after", "")
    return int(raw) if raw.isdigit() else None


def _segment_from(payload: dict[str, Any], fallback_index: int) -> TranscriptSegment:
    """Map one backend segment object to a TranscriptSegment."""
    return TranscriptSegment(
        id=int(payload.get("id", fallback_index)),
        seek=int(payload.get("seek", 0)),
        start=float(payload.get("start", 0.0)),
        end=float(payload.get("end", 0.0)),
        text=str(payload.get("text", "")),
        avg_logprob=float(payload.get("avg_logprob", 0.0)),
        no_speech_prob=float(payload.get("no_speech_prob", 0.0)),
        compression_ratio=float(payload.get("compression_ratio", 0.0)),
    )


class OpenAiTranscriptionSttClient:
    """An SttClient backed by an OpenAI-compatible transcription server."""

    def __init__(
        self,
        base_url: str,
        *,
        model: str,
        backend_name: str,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        """Initialize the client.

        Arguments:
            base_url: Base URL of the recognizer, from config not hardcoded. May
                carry a path prefix (for example a reverse-proxy mount); request
                URLs append the OpenAI path so the prefix survives.
            model: The default STT model tag sent when a request does not name
                one. Placeholder-safe; the server echoes the resolved name.
            backend_name: A short label for this recognizer (for example
                ``parakeet`` or ``whisper.cpp``), used only in error messages so a
                switchover log names which leg failed.
            http_client: Optional injected client, used by tests. When omitted a
                client is created and owned by this instance.
        """
        self._base_url = base_url.rstrip("/")
        self._model = model
        self._backend_name = backend_name
        if http_client is not None:
            self._client = http_client
            self._owns_client = False
        else:
            self._client = httpx.AsyncClient(timeout=_DEFAULT_TIMEOUT)
            self._owns_client = True

    def _url(self, path: str) -> str:
        """Build a full request URL, preserving any base-URL path prefix."""
        return f"{self._base_url}{path}"

    async def transcribe(self, request: TranscribeRequest) -> Transcript:
        """Transcribe one utterance via the recognizer's multipart endpoint.

        The audio rides as a binary file part (never base64 in JSON, audio.md
        section 2) and the recognizer is always asked for ``verbose_json`` so the
        segments and duration are available even when the caller wanted a plainer
        shape; the endpoint downshapes the result.

        Arguments:
            request: The utterance bytes and recognition parameters.

        Returns:
            The normalized transcript, with decode diagnostics filled in.

        Raises:
            SttBadAudioError: If the recognizer decodes the utterance and rejects
                it as unusable (a 400/413/415/422), which is terminal.
            SttUnavailableError: If the recognizer is unreachable, returns any
                other error status, or replies with a body that is not JSON.
        """
        model = request.model or self._model
        files = {"file": ("audio", request.audio, request.content_type)}
        data = {
            "model": model,
            "language": request.language,
            "response_format": "verbose_json",
            "temperature": str(request.temperature),
        }
        if request.prompt:
            data["prompt"] = request.prompt

        started = time.perf_counter()
        try:
            response = await self._client.post(self._url(_TRANSCRIBE_PATH), files=files, data=data)
        except httpx.HTTPError as exc:
            raise SttUnavailableError(f"{self._backend_name} backend is unreachable") from exc
        return self._read_response(response, model=model, started=started)

    async def transcribe_stream(
        self,
        chunks: AsyncIterator[bytes],
        *,
        content_type: str,
        model: str,
        language: str = "en",
        prompt: str = "",
    ) -> Transcript:
        """Stream a raw uplink body to the recognizer as it arrives (audio.md 12.2).

        The body is the audio itself, sent chunked, with the parameters in the query
        string (audio.md section 5.1, mode A). httpx pulls the next chunk only after
        the last one was written to the socket, so a slow recognizer limits how far
        ahead the caller reads, and nothing is buffered or written to disk. If
        ``chunks`` raises (the phone disconnected) the request is aborted and the
        error propagates. A body that cannot be replayed is never retried here.

        Arguments:
            chunks: The body, yielded as it arrives. Exhausting it ends the utterance.
            content_type: The uplink media type, sent unchanged.
            model: The STT model tag; empty means this client's default.
            language: Source-language hint.
            prompt: Accepted for the shared interface and not forwarded. The recognizer
                ignores it, and a query-string value would land in httpx's request log.

        Returns:
            The normalized transcript with the recognizer's ``x_sotto`` timings and
            this client's own ``forward_ms``.

        Raises:
            SttBadAudioError: If the recognizer rejects the audio (400/413/415/422).
            SttUnavailableError: If it is unreachable, busy, or not loaded.
        """
        model = model or self._model
        params = {"model": model, "language": language, "response_format": "verbose_json"}
        started = time.perf_counter()
        try:
            response = await self._client.post(
                self._url(_TRANSCRIBE_PATH),
                params=params,
                content=chunks,
                headers={"Content-Type": content_type},
            )
        except httpx.HTTPError as exc:
            raise SttUnavailableError(f"{self._backend_name} backend is unreachable") from exc
        return self._read_response(response, model=model, started=started)

    def _read_response(self, response: httpx.Response, *, model: str, started: float) -> Transcript:
        """Map a recognizer reply to a Transcript or the matching error."""
        status = response.status_code
        if status >= 400:
            # A decode/reject (bad or too-short audio) is terminal and maps to
            # 422; any other error status is a transient outage and maps to 503.
            if status in _BAD_AUDIO_STATUSES:
                raise SttBadAudioError(
                    f"{self._backend_name} backend rejected the audio ({status})"
                )
            raise SttUnavailableError(
                f"{self._backend_name} backend returned {status}",
                retry_after=_retry_after(response),
            )

        try:
            payload = response.json()
        except ValueError as exc:
            raise SttUnavailableError(
                f"{self._backend_name} backend returned a non-JSON body"
            ) from exc
        elapsed_ms = (time.perf_counter() - started) * 1000.0

        return self._transcript_from(payload, requested_model=model, decode_ms=elapsed_ms)

    @staticmethod
    def _transcript_from(
        payload: dict[str, Any], *, requested_model: str, decode_ms: float
    ) -> Transcript:
        """Normalize a verbose_json payload into a Transcript.

        Arguments:
            payload: The decoded recognizer response.
            requested_model: The tag sent, used when the reply omits ``model``.
            decode_ms: Measured wall-clock time from request to reply, in milliseconds.

        Returns:
            The normalized transcript. ``rtf`` and ``decode_ms`` are taken from the
            backend when it reports them under ``x_sotto``; otherwise they derive
            from the measured time so diagnostics are always populated.
            ``forward_ms`` is always the measured time.
        """
        duration = float(payload.get("duration", 0.0))
        segments = [_segment_from(seg, i) for i, seg in enumerate(payload.get("segments") or [])]
        x_sotto = payload.get("x_sotto") or {}
        backend_rtf = x_sotto.get("rtf")
        rtf = (
            float(backend_rtf)
            if backend_rtf is not None
            else (decode_ms / 1000.0 / duration if duration > 0 else None)
        )
        backend_decode = x_sotto.get("decode_ms")
        speculative = x_sotto.get("speculative")
        return Transcript(
            text=str(payload.get("text", "")),
            language=str(payload.get("language", "en")),
            duration=duration,
            segments=segments,
            model=str(payload.get("model") or requested_model),
            rtf=rtf,
            decode_ms=float(backend_decode) if backend_decode is not None else decode_ms,
            speculative=bool(speculative) if speculative is not None else None,
            forward_ms=decode_ms,
        )

    async def health(self) -> bool:
        """Return True if the recognizer's health probe answers 200."""
        try:
            response = await self._client.get(self._url(_HEALTH_PATH))
        except httpx.HTTPError:
            return False
        return response.status_code == 200

    async def streaming_health(self) -> bool:
        """Return True if the recognizer is healthy (its model is loaded)."""
        return await self.health()

    async def aclose(self) -> None:
        """Close the underlying client if this instance owns it."""
        if self._owns_client:
            await self._client.aclose()

    async def __aenter__(self) -> OpenAiTranscriptionSttClient:
        """Enter an async context, returning self."""
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        """Close an owned client on context exit."""
        await self.aclose()
