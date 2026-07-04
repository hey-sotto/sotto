# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Kokoro-FastAPI TTS backend.

Talks to Kokoro-FastAPI, which exposes the streaming, OpenAI-compatible
``POST /v1/audio/speech`` endpoint (server/tts/README.md, docs/specs/audio.md
section 6). Kokoro is an 82M-parameter model that runs faster than real time; it
is served out-of-process (a container in the Linux path, a native or containerized
service on the Mac), so this backend never loads a model in-process: it forwards
the synthesis request over HTTP and proxies the chunked audio straight through.

Streaming is the whole point. Kokoro flushes the ``OpusHead``/``OpusTags`` pages
and then audio sentence by sentence; this client yields each chunk as it arrives
so the endpoint can begin playback on the first chunk without buffering the whole
utterance. CI exercises it only through a mocked transport; a live run against a
real Kokoro server is a self-hosted concern.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from types import TracebackType

import httpx

from orchestrator.tts.types import (
    SpeakRequest,
    TtsBadRequestError,
    TtsUnavailableError,
)

_SPEECH_PATH = "/v1/audio/speech"
_HEALTH_PATH = "/health"

# Backend statuses that mean "the request was understood and rejected" (for
# example empty or unspeakable input), as opposed to a transient outage. These are
# terminal and map to the endpoint's 422; every other failure maps to the
# retryable 503.
_BAD_REQUEST_STATUSES = frozenset({400, 413, 415, 422})

# Synthesis of a sentence is fast, but a cold model load on the first request can
# take a while, so the read timeout is generous. Injected clients (tests) keep
# their own timeout.
_DEFAULT_TIMEOUT = httpx.Timeout(120.0, connect=10.0)


class KokoroTtsClient:
    """A TtsClient backed by a Kokoro-FastAPI server."""

    def __init__(
        self,
        base_url: str,
        *,
        model: str,
        voice: str,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        """Initialize the client.

        Arguments:
            base_url: Base URL of the Kokoro-FastAPI server, from config not
                hardcoded. May carry a path prefix (for example a reverse-proxy
                mount); request URLs append the OpenAI path so the prefix survives.
            model: The default TTS model tag sent when a request names none.
                Placeholder-safe.
            voice: The default voice id used when a request names none, so a bare
                request still synthesizes with a real voice.
            http_client: Optional injected client, used by tests. When omitted a
                client is created and owned by this instance.
        """
        self._base_url = base_url.rstrip("/")
        self._model = model
        self._voice = voice
        if http_client is not None:
            self._client = http_client
            self._owns_client = False
        else:
            self._client = httpx.AsyncClient(timeout=_DEFAULT_TIMEOUT)
            self._owns_client = True

    def _url(self, path: str) -> str:
        """Build a full request URL, preserving any base-URL path prefix."""
        return f"{self._base_url}{path}"

    async def speak(self, request: SpeakRequest) -> AsyncIterator[bytes]:
        """Synthesize speech via Kokoro-FastAPI, streaming the audio bytes.

        The request rides as a JSON body (never base64 audio, audio.md section 2)
        and the response is proxied chunk by chunk so the endpoint begins playback
        on the first chunk. An upstream error surfaces on the first iteration,
        before any audio, so the endpoint can still choose the response status.

        Arguments:
            request: The text and synthesis parameters. An empty model or voice
                resolves to this client's configured default.

        Yields:
            Raw audio bytes in order, the container header first.

        Raises:
            TtsBadRequestError: If Kokoro understands the request and rejects it
                (a 400/413/415/422), which is terminal.
            TtsUnavailableError: If Kokoro is unreachable or returns any other
                error status.
        """
        body = {
            "model": request.model or self._model,
            "input": request.input,
            "voice": request.voice or self._voice,
            "response_format": request.response_format,
            "speed": request.speed,
            "stream": request.stream,
            "sample_rate": request.sample_rate,
        }
        try:
            async with self._client.stream("POST", self._url(_SPEECH_PATH), json=body) as resp:
                if resp.status_code >= 400:
                    await resp.aread()  # drain so the connection is reusable
                    if resp.status_code in _BAD_REQUEST_STATUSES:
                        raise TtsBadRequestError(
                            f"Kokoro rejected the synthesis request ({resp.status_code})"
                        )
                    raise TtsUnavailableError(f"Kokoro backend returned {resp.status_code}")
                async for chunk in resp.aiter_bytes():
                    if chunk:
                        yield chunk
        except httpx.HTTPError as exc:
            raise TtsUnavailableError("Kokoro backend is unreachable") from exc

    async def health(self) -> bool:
        """Return True if the synthesizer's health probe answers 200."""
        try:
            response = await self._client.get(self._url(_HEALTH_PATH))
        except httpx.HTTPError:
            return False
        return response.status_code == 200

    async def aclose(self) -> None:
        """Close the underlying client if this instance owns it."""
        if self._owns_client:
            await self._client.aclose()

    async def __aenter__(self) -> KokoroTtsClient:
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
