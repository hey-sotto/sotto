# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Voice-loop latency measurement harness and budgets.

The perceived-latency win the design is built on comes from streaming: the first
spoken sentence starts while the model is still generating. To hold that win, the
three stages of a turn (STT, LLM time-to-first-token, TTS first audio chunk) each
have a budget, and the whole turn has a perceived-first-audio window. This module
pins those budgets in one place (:class:`LatencyBudget`, sourced from the design
via docs/specs/latency-budgets.md) and gives a small harness that times the STT
and TTS boundaries so the numbers can be measured against real backends.

The harness is framework-free and clock-injectable: it depends only on the STT
and TTS client protocols (docs/specs/audio.md sections 5 and 6), so the same code
measures the scripted fakes in CI and the real Parakeet and Kokoro backends on
the Mac. Only the real-backend run (a test:hardware acceptance, docs/specs/
testing.md section 1) produces numbers worth comparing to the budgets; the CI
tests verify the harness logic itself.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass

from orchestrator.stt.types import SttClient, TranscribeRequest
from orchestrator.tts.types import SpeakRequest, TtsClient

# The measurement clock. A monotonic, non-wall-clock source so a pause in the
# system clock never yields a negative or jumped interval; injectable so tests
# stay deterministic without sleeping.
type Clock = Callable[[], float]


@dataclass(frozen=True, slots=True)
class LatencyBudget:
    """Per-stage perceived-latency budgets for one short voice turn.

    The numbers are the design's targets (FIG 3, "Request lifecycle & latency
    budget"): STT in the ~100 to 200 ms class, LLM time-to-first-token ~400 ms,
    Kokoro first audio chunk ~150 ms, and a perceived-first-audio window of 1.5
    to 2.5 s for a short command. They are objective thresholds that only mean
    something on real silicon (docs/specs/testing.md section 1), so this class is
    the shared definition both the docs and the hardware run measure against.

    Arguments:
        stt_ms: Upper bound on transcription wall-clock for a short utterance.
        llm_ttft_ms: Upper bound on LLM time-to-first-token.
        tts_first_chunk_ms: Upper bound on time to the first synthesized audio
            chunk, the latency that gates when the phone can start playback.
        end_to_end_low_ms: Low end of the perceived-first-audio window.
        end_to_end_high_ms: High end of the perceived-first-audio window.
    """

    stt_ms: float
    llm_ttft_ms: float
    tts_first_chunk_ms: float
    end_to_end_low_ms: float
    end_to_end_high_ms: float

    @classmethod
    def design_default(cls) -> LatencyBudget:
        """Return the budgets pinned by the design and the latency spec."""
        return cls(
            stt_ms=200.0,
            llm_ttft_ms=400.0,
            tts_first_chunk_ms=150.0,
            end_to_end_low_ms=1500.0,
            end_to_end_high_ms=2500.0,
        )


@dataclass(frozen=True, slots=True)
class TranscriptionLatency:
    """One transcription's measured latency (docs/specs/audio.md section 5).

    Arguments:
        measured_ms: Wall-clock around the ``transcribe`` call, the number the
            budget check uses. Independent of the backend's own reporting.
        decode_ms: The backend-reported decode time, or None if it reported none.
        rtf: The backend-reported real-time factor, or None.
        audio_duration_s: The decoded audio duration in seconds.
        model: The resolved backend model name.
    """

    measured_ms: float
    decode_ms: float | None
    rtf: float | None
    audio_duration_s: float
    model: str

    def within(self, budget: LatencyBudget) -> bool:
        """Return True if the measured latency is within the STT budget."""
        return self.measured_ms <= budget.stt_ms


@dataclass(frozen=True, slots=True)
class SynthesisLatency:
    """One synthesis stream's measured latency (docs/specs/audio.md section 6).

    Arguments:
        first_chunk_ms: Wall-clock from the request to the first audio chunk, the
            latency that gates when the phone can begin playback. Equal to
            ``total_ms`` when the stream produced no chunks.
        total_ms: Wall-clock from the request to the last chunk.
        chunk_count: Number of chunks streamed.
        byte_count: Total audio bytes streamed.
    """

    first_chunk_ms: float
    total_ms: float
    chunk_count: int
    byte_count: int

    def within(self, budget: LatencyBudget) -> bool:
        """Return True if the first chunk arrived within the TTS budget."""
        return self.first_chunk_ms <= budget.tts_first_chunk_ms


async def measure_transcription(
    client: SttClient,
    request: TranscribeRequest,
    *,
    clock: Clock = time.perf_counter,
) -> TranscriptionLatency:
    """Time one transcription through the STT boundary.

    Arguments:
        client: The STT backend to measure (real recognizer or a scripted fake).
        request: The utterance to transcribe.
        clock: The monotonic clock to read; injectable for deterministic tests.

    Returns:
        The measured wall-clock latency alongside the backend's own diagnostics.
    """
    started = clock()
    transcript = await client.transcribe(request)
    measured_ms = (clock() - started) * 1000.0
    return TranscriptionLatency(
        measured_ms=measured_ms,
        decode_ms=transcript.decode_ms,
        rtf=transcript.rtf,
        audio_duration_s=transcript.duration,
        model=transcript.model,
    )


async def measure_synthesis(
    client: TtsClient,
    request: SpeakRequest,
    *,
    clock: Clock = time.perf_counter,
) -> SynthesisLatency:
    """Time one synthesis stream through the TTS boundary.

    Captures time-to-first-chunk (the latency that lets playback start) and total
    stream time by draining the whole stream, so it measures the streaming
    behavior rather than a single buffered blob.

    Arguments:
        client: The TTS backend to measure (real synthesizer or a scripted fake).
        request: The synthesis request.
        clock: The monotonic clock to read; injectable for deterministic tests.

    Returns:
        The first-chunk and total latency, plus the chunk and byte counts.
    """
    started = clock()
    first_chunk_ms: float | None = None
    chunk_count = 0
    byte_count = 0
    async for chunk in client.speak(request):
        if first_chunk_ms is None:
            first_chunk_ms = (clock() - started) * 1000.0
        chunk_count += 1
        byte_count += len(chunk)
    total_ms = (clock() - started) * 1000.0
    if first_chunk_ms is None:
        first_chunk_ms = total_ms
    return SynthesisLatency(
        first_chunk_ms=first_chunk_ms,
        total_ms=total_ms,
        chunk_count=chunk_count,
        byte_count=byte_count,
    )
