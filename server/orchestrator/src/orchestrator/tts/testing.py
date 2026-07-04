# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Deterministic TTS clients for tests.

ScriptedTtsClient is the shared fake both the endpoint tests and the voice-loop
tests build against. It touches no network and loads no model, so the default
suite runs with no synthesizer. See docs/specs/audio.md section 6.
"""

from __future__ import annotations

from collections.abc import AsyncIterator

from orchestrator.tts.types import (
    SpeakRequest,
    TtsBadRequestError,
    TtsUnavailableError,
)

# Default scripted audio: a container header (OpusHead/OpusTags stand-ins) then
# one sentence of audio, so a test sees the header-first streaming order.
_DEFAULT_CHUNKS = [b"OpusHead", b"OpusTags", b"audio"]


class ScriptedTtsClient:
    """A TtsClient that streams a fixed list of audio chunks.

    Arguments:
        chunks: Yielded in order on each ``speak`` call. Defaults to a small
            header-then-audio sequence so a test need not supply one.
        unavailable: When true, ``speak`` raises TtsUnavailableError on the first
            iteration and ``health`` reports False, exercising the endpoint's 503
            path.
        bad_request: When true, ``speak`` raises TtsBadRequestError on the first
            iteration, exercising the endpoint's terminal 422 path.
        healthy: The verdict ``health`` reports when not ``unavailable``.
    """

    def __init__(
        self,
        chunks: list[bytes] | None = None,
        *,
        unavailable: bool = False,
        bad_request: bool = False,
        healthy: bool = True,
    ) -> None:
        self._chunks = list(chunks) if chunks is not None else list(_DEFAULT_CHUNKS)
        self._unavailable = unavailable
        self._bad_request = bad_request
        self._healthy = healthy
        self.calls: list[SpeakRequest] = []

    async def speak(self, request: SpeakRequest) -> AsyncIterator[bytes]:
        """Record the call and stream the scripted chunks."""
        self.calls.append(request)
        if self._unavailable:
            raise TtsUnavailableError("scripted client is unavailable")
        if self._bad_request:
            raise TtsBadRequestError("scripted client rejects the request")
        for chunk in self._chunks:
            yield chunk

    async def health(self) -> bool:
        """Report the configured health verdict."""
        return self._healthy and not self._unavailable
