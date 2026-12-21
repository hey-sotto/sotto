# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors

"""Tests for the voice-loop latency measurement harness.

The harness times the STT and TTS boundaries so a human can run it against real
Parakeet and Kokoro on the Mac (a test:hardware acceptance) and compare the
numbers to the budgets in docs/specs/latency-budgets.md. These test:ci tests pin
the harness logic with the scripted fakes and an injected deterministic clock, so
they assert what the harness measures without depending on wall-clock timing or
any real model. See docs/specs/testing.md section 1.
"""

from __future__ import annotations

from collections.abc import Callable

import pytest

from orchestrator.latency import (
    LatencyBudget,
    SynthesisLatency,
    TranscriptionLatency,
    measure_synthesis,
    measure_transcription,
)
from orchestrator.stt.testing import ScriptedSttClient
from orchestrator.stt.types import TranscribeRequest, Transcript
from orchestrator.tts.testing import ScriptedTtsClient
from orchestrator.tts.types import SpeakRequest


def _clock(ticks: list[float]) -> Callable[[], float]:
    """A deterministic monotonic clock that returns each tick in order."""
    values = iter(ticks)
    return lambda: next(values)


def _transcribe_request() -> TranscribeRequest:
    return TranscribeRequest(
        audio=b"ogg-opus-bytes",
        content_type="audio/ogg; codecs=opus",
        model="parakeet-tdt-0.6b-v2",
    )


def _speak_request() -> SpeakRequest:
    return SpeakRequest(input="Your ten minute timer is set.", model="kokoro")


def test_default_budget_matches_the_design_numbers() -> None:
    budget = LatencyBudget.design_default()
    assert budget.stt_ms == 200.0
    assert budget.llm_ttft_ms == 400.0
    assert budget.tts_first_chunk_ms == 150.0
    assert budget.end_to_end_low_ms == 1500.0
    assert budget.end_to_end_high_ms == 2500.0


async def test_measure_transcription_reports_backend_and_wallclock() -> None:
    transcript = Transcript(
        text="set a timer for ten minutes",
        language="en",
        duration=2.34,
        model="parakeet-tdt-0.6b-v2",
        rtf=0.06,
        decode_ms=142.0,
    )
    client = ScriptedSttClient([transcript])

    result = await measure_transcription(client, _transcribe_request(), clock=_clock([1.0, 1.15]))

    assert isinstance(result, TranscriptionLatency)
    assert result.measured_ms == pytest.approx(150.0)
    assert result.decode_ms == 142.0
    assert result.rtf == 0.06
    assert result.audio_duration_s == 2.34
    assert result.model == "parakeet-tdt-0.6b-v2"


async def test_transcription_within_budget_classification() -> None:
    budget = LatencyBudget.design_default()
    client = ScriptedSttClient([Transcript(text="ok", model="parakeet-tdt-0.6b-v2")])

    fast = await measure_transcription(client, _transcribe_request(), clock=_clock([0.0, 0.15]))
    slow = await measure_transcription(client, _transcribe_request(), clock=_clock([0.0, 0.30]))

    assert fast.within(budget) is True
    assert slow.within(budget) is False


async def test_measure_synthesis_captures_first_chunk_before_total() -> None:
    client = ScriptedTtsClient([b"OpusHead", b"OpusTags", b"audio-bytes"])

    result = await measure_synthesis(client, _speak_request(), clock=_clock([0.0, 0.05, 0.20]))

    assert isinstance(result, SynthesisLatency)
    assert result.first_chunk_ms == pytest.approx(50.0)
    assert result.total_ms == pytest.approx(200.0)
    assert result.first_chunk_ms < result.total_ms
    assert result.chunk_count == 3
    assert result.byte_count == len(b"OpusHead") + len(b"OpusTags") + len(b"audio-bytes")


async def test_synthesis_within_budget_classification() -> None:
    budget = LatencyBudget.design_default()
    client = ScriptedTtsClient([b"OpusHead", b"OpusTags", b"audio-bytes"])

    fast = await measure_synthesis(client, _speak_request(), clock=_clock([0.0, 0.05, 0.20]))
    slow = await measure_synthesis(client, _speak_request(), clock=_clock([0.0, 0.30, 0.50]))

    assert fast.within(budget) is True
    assert slow.within(budget) is False


async def test_measure_synthesis_empty_stream_first_chunk_equals_total() -> None:
    client = ScriptedTtsClient([])

    result = await measure_synthesis(client, _speak_request(), clock=_clock([0.0, 0.30]))

    assert result.chunk_count == 0
    assert result.byte_count == 0
    assert result.first_chunk_ms == pytest.approx(300.0)
    assert result.first_chunk_ms == result.total_ms
