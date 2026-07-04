# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Core data types for the text-to-speech client boundary.

These are framework-free: a dataclass, two exceptions, and a protocol, importable
without pulling in FastAPI or any TTS backend. They are the shared contract from
docs/specs/audio.md section 6: the ``/v1/audio/speech`` endpoint and every
backend (the real Kokoro-FastAPI server, the scripted fake) speak in these types
so the HTTP layer never depends on a concrete synthesizer.

Synthesis streams. The endpoint pipes the backend's audio to the client sentence
by sentence, so the boundary yields raw audio bytes as they are produced rather
than buffering a whole utterance (audio.md section 6.2).
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Protocol


class TtsUnavailableError(RuntimeError):
    """The TTS backend cannot synthesize right now.

    Raised when the synthesizer is unreachable or its model is not loaded, so the
    endpoint maps it to ``503`` with a ``Retry-After``. It is never raised for a
    malformed request; that is the endpoint's ``422`` via
    :class:`TtsBadRequestError`.
    """


class TtsBadRequestError(ValueError):
    """The synthesizer accepted the request and rejected it as unusable.

    Raised when the backend answers with a client-fault status (for example empty
    or unspeakable input), so the endpoint maps it to ``422``. This is terminal,
    unlike :class:`TtsUnavailableError`: retrying the same request will fail
    again, so no ``Retry-After`` is offered.
    """


@dataclass(slots=True)
class SpeakRequest:
    """A single synthesis request handed to a backend (audio.md section 6.1).

    Arguments:
        input: The text to speak. Plain speech only, no markdown, per the design's
            spoken-output rule; the backend treats it literally.
        model: The requested TTS model tag. Placeholder-safe; the backend maps it
            to the loaded model. Empty resolves to the configured default.
        voice: The voice id to synthesize with. Empty resolves to the configured
            default voice, so a bare request still names a real voice.
        response_format: Output container/codec, one of ``opus``, ``pcm``,
            ``wav``, ``flac``. ``opus`` is Ogg/Opus per audio.md section 3.2.
        speed: Playback rate multiplier, 0.5 to 2.0.
        stream: When true, the backend flushes audio as synthesized. The voice
            loop always sets true.
        sample_rate: Output sample rate in Hz. Kokoro is native 24 kHz.
    """

    input: str
    model: str = ""
    voice: str = ""
    response_format: str = "opus"
    speed: float = 1.0
    stream: bool = True
    sample_rate: int = 24000


class TtsClient(Protocol):
    """The mockable boundary every TTS backend implements.

    Implementations synthesize speech and stream the audio bytes as produced. They
    must be cancellable: if the consumer stops iterating (barge-in), the backend
    connection is torn down promptly.
    """

    def speak(self, request: SpeakRequest) -> AsyncIterator[bytes]:
        """Synthesize speech and yield audio bytes in order as produced.

        The first bytes carry the container header (for Ogg/Opus the ``OpusHead``
        and ``OpusTags`` pages) so the client can configure its decoder before any
        audio (audio.md section 6.2).

        Raises:
            TtsBadRequestError: If the synthesizer rejects the request as unusable.
            TtsUnavailableError: If the synthesizer is unreachable or not loaded.
                Both surface on the first iteration, before any audio is yielded.
        """
        ...

    async def health(self) -> bool:
        """Return True if the backend is reachable."""
        ...
