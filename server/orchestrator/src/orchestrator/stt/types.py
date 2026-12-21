# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors

"""Core data types for the speech-to-text client boundary.

These are framework-free dataclasses and a protocol, importable without pulling
in FastAPI or any STT backend. They are the shared contract from
docs/specs/audio.md section 5: the ``/v1/audio/transcriptions`` endpoint and
every backend (the real Parakeet server, the scripted fake) speak in these types
so the HTTP layer never depends on a concrete recognizer.

The Mac recognizer (Parakeet TDT 0.6B v2 through sherpa-onnx, on the CPU) is a
batch recognizer: the phone owns endpointing and delimits a complete utterance by
closing the uplink body (audio.md section 4), so the boundary returns one transcript
rather than a partial stream. A raw uplink body can be streamed in as it arrives
(:meth:`StreamingSttClient.transcribe_stream`); a buffered utterance goes through
:meth:`SttClient.transcribe`.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Protocol


class SttUnavailableError(RuntimeError):
    """The STT backend cannot serve a transcription right now.

    Raised when the recognizer is unreachable or its model is not loaded, so the
    endpoint maps it to ``503`` with a ``Retry-After`` (audio.md section 5.2). It
    is never raised for undecodable or too-short audio; that is the endpoint's
    ``422`` via :class:`SttBadAudioError`.

    Arguments:
        message: A content-free description, safe to log.
        retry_after: The recognizer's own ``Retry-After`` seconds when it sent one, so
            a streamed request can hand the same hint to the phone.
    """

    def __init__(self, message: str = "", *, retry_after: int | None = None) -> None:
        super().__init__(message)
        self.retry_after = retry_after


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
        decode_ms: Decode time in milliseconds as the recognizer reports it (wall
            clock when it reports none), or None. Surfaced under ``x_sotto``.
        speculative: True when the recognizer answered from its speculative decode
            (audio.md section 12.3), or None when it did not say.
        forward_ms: The orchestrator's own time from the first byte forwarded to the
            recognizer's reply, in milliseconds, or None. Content-free.
    """

    text: str
    language: str = "en"
    duration: float = 0.0
    segments: list[TranscriptSegment] = field(default_factory=list)
    model: str = ""
    rtf: float | None = None
    decode_ms: float | None = None
    speculative: bool | None = None
    forward_ms: float | None = None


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


class StreamingSttClient(Protocol):
    """An STT backend that takes a raw uplink body as a stream (audio.md section 12.2).

    The body cannot be replayed, so there is no fallback for a streamed request: an
    unavailable recognizer is the phone's cue to keep its own text.
    """

    async def transcribe_stream(
        self,
        chunks: AsyncIterator[bytes],
        *,
        content_type: str,
        model: str,
        language: str = "en",
        prompt: str = "",
    ) -> Transcript:
        """Forward ``chunks`` as they arrive and return the recognizer's transcript.

        Closing the iterator is the end of the utterance. If the iterator raises (the
        phone disconnected), the upstream request is cancelled and the error
        propagates unchanged.

        Raises:
            SttUnavailableError: If the recognizer is unreachable, busy, or not loaded.
            SttBadAudioError: If the recognizer rejects the audio.
        """
        ...

    async def streaming_health(self) -> bool:
        """Return True if the streaming recognizer is healthy and its model loaded."""
        ...
