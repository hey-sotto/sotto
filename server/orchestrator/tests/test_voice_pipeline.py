# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Unit tests for the voice-turn internals (audio.md section 7).

These exercise the streaming sentence splitter that drives the sentence-by-sentence
TTS trick and the turn registry that correlates the two HTTP streams and carries
the barge-in signal, without the HTTP layer.
"""

from __future__ import annotations

from orchestrator.tts.testing import ScriptedTtsClient
from orchestrator.voice import (
    SentenceSplitter,
    VoiceTurnChannel,
    synthesize_sentence,
)


def test_splitter_holds_incomplete_sentence_until_boundary() -> None:
    splitter = SentenceSplitter()
    # No terminator followed by whitespace yet, so nothing is complete.
    assert splitter.feed("Your ten ") == []
    assert splitter.feed("minute timer") == []
    # A closing period with no trailing space is still incomplete on the wire.
    assert splitter.feed(" is set.") == []
    # Flushing the tail yields the final sentence with its full char span.
    tail = splitter.flush()
    assert tail == (0, 29, "Your ten minute timer is set.")


def test_splitter_emits_each_sentence_with_char_offsets() -> None:
    splitter = SentenceSplitter()
    out = splitter.feed("Hi there. How are you? ")
    assert out == [(0, 9, "Hi there."), (10, 22, "How are you?")]
    # Everything was consumed, so the flush is empty.
    assert splitter.flush() is None


def test_splitter_offsets_are_absolute_across_feeds() -> None:
    splitter = SentenceSplitter()
    assert splitter.feed("One. ") == [(0, 4, "One.")]
    # The second sentence's offset continues from the full text, not the buffer.
    assert splitter.feed("Two more words here! ") == [(5, 25, "Two more words here!")]


async def test_synthesize_pushes_audio_and_returns_mark() -> None:
    channel = VoiceTurnChannel()
    tts = ScriptedTtsClient([b"OpusHead", b"audio"])
    mark = await synthesize_sentence(
        tts,
        channel,
        "Hello there.",
        char_start=0,
        char_end=12,
        sentence_index=0,
        audio_ms_offset=0,
        voice="af_heart",
        speed=1.0,
    )
    assert mark == {"sentence_index": 0, "char_start": 0, "char_end": 12, "audio_ms_offset": 0}

    chunks: list[bytes] = []
    while not channel.queue.empty():
        chunks.append(channel.queue.get_nowait())
    assert chunks == [b"OpusHead", b"audio"]


async def test_synthesize_stops_on_barge_in() -> None:
    """A downlink that has been aborted (barge-in) stops synthesis (audio.md 7.3)."""
    channel = VoiceTurnChannel()
    channel.aborted.set()
    tts = ScriptedTtsClient([b"OpusHead", b"audio"])
    mark = await synthesize_sentence(
        tts,
        channel,
        "Hello there.",
        char_start=0,
        char_end=12,
        sentence_index=0,
        audio_ms_offset=0,
        voice="af_heart",
        speed=1.0,
    )
    # No mark is produced and no audio is pushed once the turn is aborted.
    assert mark is None
    assert channel.queue.empty()


async def test_channel_close_signals_end_of_downlink() -> None:
    channel = VoiceTurnChannel()
    await channel.put(b"audio")
    await channel.close()
    assert channel.queue.get_nowait() == b"audio"
    assert channel.queue.get_nowait() is None


async def test_channel_aborts_a_stalled_reader_at_the_buffer_cap() -> None:
    """A downlink that fills past the buffered-bytes cap trips abort (memory bound).

    A reader that opens the GET but never drains would otherwise let the synthesis
    side buffer the whole reply in memory. The channel caps resident bytes: once the
    ceiling is crossed the abort flag is set, which the synthesis loop observes and
    stops feeding, and further pushes are dropped.
    """
    channel = VoiceTurnChannel(max_buffer_bytes=8)
    await channel.put(b"12345")  # under the cap
    assert not channel.aborted.is_set()
    await channel.put(b"67890")  # crosses the cap
    assert channel.aborted.is_set()

    # A push onto an aborted channel is dropped, so the stalled reader stops growing.
    depth = channel.queue.qsize()
    await channel.put(b"more")
    assert channel.queue.qsize() == depth


async def test_channel_note_drained_frees_headroom() -> None:
    """Draining bytes to the wire frees buffer headroom so a healthy reader never trips."""
    channel = VoiceTurnChannel(max_buffer_bytes=8)
    await channel.put(b"12345")
    channel.note_drained(5)
    # With the earlier bytes drained, another push stays under the cap.
    await channel.put(b"6789")
    assert not channel.aborted.is_set()
