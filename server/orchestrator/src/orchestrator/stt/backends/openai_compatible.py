# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Shared OpenAI-compatible transcription backend.

Both recognizers SOTTO ships (Parakeet V3 via parakeet-mlx on the Mac, whisper.cpp
in the Linux container path and as the multilingual fallback) expose the same
OpenAI transcription shape: a multipart ``POST /v1/audio/transcriptions``
returning ``verbose_json`` plus a ``GET /health`` probe (server/stt/README.md,
docs/specs/audio.md section 5). This client speaks exactly that shape, so the two
backends are thin subclasses that differ only in the name they log.

The orchestrator never loads a model in-process: it forwards the complete
utterance to the recognizer over HTTP and normalizes the reply. CI exercises this
only through a mocked transport; a live run against a real recognizer is a
hardware-backed, self-hosted concern.
"""

from __future__ import annotations

import time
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

        status = response.status_code
        if status >= 400:
            # A decode/reject (bad or too-short audio) is terminal and maps to
            # 422; any other error status is a transient outage and maps to 503.
            if status in _BAD_AUDIO_STATUSES:
                raise SttBadAudioError(
                    f"{self._backend_name} backend rejected the audio ({status})"
                )
            raise SttUnavailableError(f"{self._backend_name} backend returned {status}")

        try:
            payload = response.json()
        except ValueError as exc:
            raise SttUnavailableError(
                f"{self._backend_name} backend returned a non-JSON body"
            ) from exc
        decode_ms = (time.perf_counter() - started) * 1000.0

        return self._transcript_from(payload, requested_model=model, decode_ms=decode_ms)

    @staticmethod
    def _transcript_from(
        payload: dict[str, Any], *, requested_model: str, decode_ms: float
    ) -> Transcript:
        """Normalize a verbose_json payload into a Transcript.

        Arguments:
            payload: The decoded recognizer response.
            requested_model: The tag sent, used when the reply omits ``model``.
            decode_ms: Measured wall-clock decode time, in milliseconds.

        Returns:
            The normalized transcript. ``rtf`` is taken from the backend when it
            reports one under ``x_sotto``, otherwise derived from ``decode_ms``
            over the reported duration so diagnostics are always populated.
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
        return Transcript(
            text=str(payload.get("text", "")),
            language=str(payload.get("language", "en")),
            duration=duration,
            segments=segments,
            model=str(payload.get("model") or requested_model),
            rtf=rtf,
            decode_ms=decode_ms,
        )

    async def health(self) -> bool:
        """Return True if the recognizer's health probe answers 200."""
        try:
            response = await self._client.get(self._url(_HEALTH_PATH))
        except httpx.HTTPError:
            return False
        return response.status_code == 200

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
