# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""The STT switchover: a primary recognizer with a whisper.cpp fallback.

On the Mac, Parakeet V3 runs natively on the Neural Engine and whisper.cpp is a
standby (server/stt/README.md). :class:`FallbackSttClient` composes two
:class:`~orchestrator.stt.types.SttClient` backends behind the same interface: it
serves from the primary and fails over to the secondary only when the primary is
unavailable (a cold or crashed recognizer), so a transient outage of one leg does
not fail the turn. It is itself an ``SttClient``, so the transcription endpoint
neither knows nor cares whether one recognizer or two sit behind it.

The switchover is reactive, not health-polled: the primary is tried on every turn
and the fallback engages only after it actually fails, so a recovered primary is
picked up immediately with no probe.
"""

from __future__ import annotations

import logging
from types import TracebackType

from orchestrator.stt.types import (
    SttClient,
    SttUnavailableError,
    TranscribeRequest,
    Transcript,
)

logger = logging.getLogger(__name__)


class FallbackSttClient:
    """An SttClient that fails over from a primary recognizer to a secondary."""

    def __init__(self, primary: SttClient, fallback: SttClient) -> None:
        """Initialize the switchover.

        Arguments:
            primary: The preferred recognizer, tried first on every turn (Parakeet
                on the Mac).
            fallback: The standby recognizer, engaged only when the primary is
                unavailable (whisper.cpp).
        """
        self._primary = primary
        self._fallback = fallback

    async def transcribe(self, request: TranscribeRequest) -> Transcript:
        """Transcribe via the primary, falling over to the secondary if it is down.

        A :class:`~orchestrator.stt.types.SttBadAudioError` is terminal and
        propagates unchanged: the primary decoded the utterance and rejected it as
        undecodable or too short, so the same bytes fail on the fallback too and a
        second decode is wasted (audio.md section 5.2). Only an
        :class:`SttUnavailableError` (a cold or crashed recognizer) triggers the
        switchover; if the fallback is also unavailable, that error propagates so
        the endpoint returns 503.

        Arguments:
            request: The utterance bytes and recognition parameters.

        Returns:
            The transcript from whichever recognizer served the turn.

        Raises:
            SttBadAudioError: If the primary rejects the audio as unusable.
            SttUnavailableError: If both recognizers are unavailable.
        """
        try:
            return await self._primary.transcribe(request)
        except SttUnavailableError as exc:
            logger.warning("primary STT unavailable, switching to fallback: %s", exc)
        return await self._fallback.transcribe(request)

    async def health(self) -> bool:
        """Return True if either recognizer is reachable.

        The primary is probed first and short-circuits, so a healthy primary
        answers without touching the fallback.
        """
        if await self._primary.health():
            return True
        return await self._fallback.health()

    async def aclose(self) -> None:
        """Close both backends, releasing any httpx client each owns.

        Each backend closes only a client it created (an injected one is left
        alone), so this is safe to call on a composite built from owned clients. A
        backend without an ``aclose`` (the scripted test fake) is skipped.
        """
        for backend in (self._primary, self._fallback):
            close = getattr(backend, "aclose", None)
            if close is not None:
                await close()

    async def __aenter__(self) -> FallbackSttClient:
        """Enter an async context, returning self."""
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        """Close both backends on context exit."""
        await self.aclose()
