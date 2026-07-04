# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Deterministic STT clients for tests.

ScriptedSttClient is the shared fake both the endpoint tests and the voice-loop
tests build against. It touches no network and loads no model, so the default
suite runs with no recognizer and no GPU. See docs/specs/audio.md section 5.
"""

from __future__ import annotations

from orchestrator.stt.types import (
    SttBadAudioError,
    SttUnavailableError,
    TranscribeRequest,
    Transcript,
)


class ScriptedSttClient:
    """An SttClient driven by a fixed list of transcripts.

    Arguments:
        transcripts: Returned in order, one per ``transcribe`` call. The last is
            repeated once the queue is exhausted so a test need not size it
            exactly.
        unavailable: When true, every ``transcribe`` raises SttUnavailableError
            and ``health`` reports False, exercising the endpoint's 503 path.
        bad_audio: When true, every ``transcribe`` raises SttBadAudioError,
            exercising the endpoint's terminal 422 path.
        healthy: The verdict ``health`` reports when not ``unavailable``.
    """

    def __init__(
        self,
        transcripts: list[Transcript] | None = None,
        *,
        unavailable: bool = False,
        bad_audio: bool = False,
        healthy: bool = True,
    ) -> None:
        self._transcripts = list(transcripts or [])
        self._index = 0
        self._unavailable = unavailable
        self._bad_audio = bad_audio
        self._healthy = healthy
        self.calls: list[TranscribeRequest] = []

    async def transcribe(self, request: TranscribeRequest) -> Transcript:
        """Record the call and return the next scripted transcript."""
        self.calls.append(request)
        if self._unavailable:
            raise SttUnavailableError("scripted client is unavailable")
        if self._bad_audio:
            raise SttBadAudioError("scripted client rejects the audio")
        if not self._transcripts:
            return Transcript(text="", model=request.model)
        if self._index < len(self._transcripts):
            transcript = self._transcripts[self._index]
            self._index += 1
        else:
            transcript = self._transcripts[-1]
        return transcript

    async def health(self) -> bool:
        """Report the configured health verdict."""
        return self._healthy and not self._unavailable
