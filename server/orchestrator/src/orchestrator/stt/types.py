# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Core data types for the speech-to-text client boundary.

These are framework-free dataclasses and a protocol, importable without pulling
in FastAPI or any STT backend. They are the shared contract from
docs/specs/audio.md section 5: the ``/v1/audio/transcriptions`` endpoint and
every backend (the real Parakeet server, the scripted fake) speak in these types
so the HTTP layer never depends on a concrete recognizer.

Parakeet V3 is a batch recognizer: the phone owns endpointing and delimits a
complete utterance by closing the uplink body (audio.md section 4), so the
boundary takes the whole utterance's bytes and returns one transcript rather
than a partial stream.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Protocol


class SttUnavailableError(RuntimeError):
    """The STT backend cannot serve a transcription right now.

    Raised when the recognizer is unreachable or its model is not loaded, so the
    endpoint maps it to ``503`` with a ``Retry-After`` (audio.md section 5.2). It
    is never raised for undecodable or too-short audio; that is the endpoint's
    ``422`` via :class:`SttBadAudioError`.
    """


class SttBadAudioError(ValueError):
    """The recognizer decoded the utterance and rejected it as unusable.

    Raised when the backend answers with a client-fault status (undecodable or
    too-short audio), so the endpoint maps it to ``422`` (audio.md section 5.2).
    This is terminal, unlike :class:`SttUnavailableError`: retrying the same bytes
    will fail again, so no ``Retry-After`` is offered.
    """


@dataclass(slots=True)
class TranscriptSegment:
    """One recognized segment with its timing (audio.md section 5.2).

    Arguments:
        id: Zero-based segment index within the utterance.
        seek: Decoder seek offset, echoed for OpenAI-shape compatibility.
        start: Segment start time in seconds.
        end: Segment end time in seconds.
        text: The segment's transcript.
        avg_logprob: Mean token log-probability, a confidence proxy.
        no_speech_prob: Probability the segment is non-speech.
        compression_ratio: Text compression ratio, a hallucination proxy.
    """

    id: int
    seek: int
    start: float
    end: float
    text: str
    avg_logprob: float = 0.0
    no_speech_prob: float = 0.0
    compression_ratio: float = 0.0


@dataclass(slots=True)
class Transcript:
    """The result of transcribing one utterance (audio.md section 5.2).

    Arguments:
        text: The full transcript, the only field a minimal client must read.
        language: The recognized (or hinted) source language, ISO 639-1.
        duration: Audio duration in seconds, as decoded by the backend.
        segments: Per-segment timing; empty when the backend emits none.
        model: The resolved backend model name, echoed because the requested tag
            is placeholder-safe and may differ.
        rtf: Real-time factor (decode time over audio duration), or None.
        decode_ms: Wall-clock decode time in milliseconds, or None. Surfaced under
            the response ``x_sotto`` diagnostics object.
    """

    text: str
    language: str = "en"
    duration: float = 0.0
    segments: list[TranscriptSegment] = field(default_factory=list)
    model: str = ""
    rtf: float | None = None
    decode_ms: float | None = None


@dataclass(slots=True)
class TranscribeRequest:
    """A single transcription request handed to a backend.

    Arguments:
        audio: The complete utterance bytes, exactly as received on the uplink.
            Never base64; the raw container bytes (audio.md section 2).
        content_type: The uplink media type, for example
            ``audio/ogg; codecs=opus`` or a WAV type from the multipart mode, so
            the backend can label the file part it forwards.
        model: The requested STT model tag. Placeholder-safe; the backend maps it
            to the loaded model and echoes the resolved name.
        language: Source-language hint, ISO 639-1.
        prompt: Optional biasing context (names, jargon) to steer recognition.
        temperature: Sampling temperature for the recognizer.
    """

    audio: bytes
    content_type: str
    model: str
    language: str = "en"
    prompt: str = ""
    temperature: float = 0.0


class SttClient(Protocol):
    """The mockable boundary every STT backend implements.

    Implementations transcribe a complete utterance and must be cancellable: if
    the consumer aborts, the backend connection is torn down promptly.
    """

    async def transcribe(self, request: TranscribeRequest) -> Transcript:
        """Transcribe one complete utterance.

        Raises:
            SttUnavailableError: If the recognizer is unreachable or not loaded.
            SttBadAudioError: If the recognizer rejects the audio as undecodable
                or too short.
        """
        ...

    async def health(self) -> bool:
        """Return True if the backend is reachable."""
        ...
