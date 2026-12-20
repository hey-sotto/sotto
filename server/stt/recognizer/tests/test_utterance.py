# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors

"""Timeline and speculative-decode rule (audio.md 12.3), without any recognizer."""

import numpy as np
import pytest

from recognizer.config import Settings
from recognizer.opus import OpusStreamDecoder
from recognizer.utterance import AudioTooLong, BadAudio, Utterance

from .oggtools import SAMPLES_PER_20MS, OggBuilder, opus_packets

HEAD, SPEECH = opus_packets("speech.opus")
_, SILENCE = opus_packets("silence.opus")
DTX_UPDATE = bytes([(9 << 3) | 0])  # TOC only: a DTX update packet
MS = 48  # samples per ms at 48 kHz


def settings(**kw) -> Settings:
    return Settings(**kw)


def opus_utt(builder: OggBuilder, **kw) -> Utterance:
    utt = Utterance("opus", settings(**kw))
    utt.feed(builder.bytes())
    return utt


def test_speech_then_dtx_gap_over_300ms_queues_a_snapshot_valid_at_close():
    b = OggBuilder(HEAD)
    b.page(SPEECH[:20])
    b.page(SILENCE[:2])  # quiet, non-speech
    b.page([DTX_UPDATE], gap_samples=400 * MS)  # next packet arrives after a 400 ms gap
    utt = opus_utt(b)
    snaps = utt.take_snapshots()
    assert len(snaps) == 1
    assert utt.cache_valid(snaps[0])
    assert snaps[0].duration_ms < utt.full().duration_ms


def test_speech_resuming_after_the_gap_invalidates_the_cache():
    b = OggBuilder(HEAD)
    b.page(SPEECH[:20])
    b.page(SPEECH[20:40], gap_samples=400 * MS)
    utt = opus_utt(b)
    snaps = utt.take_snapshots()
    assert len(snaps) == 1
    assert not utt.cache_valid(snaps[0])


def test_gap_shorter_than_300ms_queues_nothing():
    b = OggBuilder(HEAD)
    b.page(SPEECH[:20])
    b.page(SPEECH[20:40], gap_samples=200 * MS)
    utt = opus_utt(b)
    assert utt.take_snapshots() == []


def test_dtx_update_packets_do_not_count_as_speech():
    b = OggBuilder(HEAD)
    b.page(SPEECH[:20])
    b.page([DTX_UPDATE], gap_samples=180 * MS)  # update at 200 ms into the gap
    b.page([DTX_UPDATE], gap_samples=180 * MS)  # and again, 400 ms into the gap
    utt = opus_utt(b)
    snaps = utt.take_snapshots()
    assert len(snaps) == 1
    assert utt.cache_valid(snaps[0])


def test_speculate_now_covers_wall_clock_gaps_once_per_speech_epoch():
    b = OggBuilder(HEAD)
    b.page(SPEECH[:20])
    utt = opus_utt(b)
    first = utt.speculate_now()
    assert first is not None and utt.cache_valid(first)
    assert utt.speculate_now() is None


def test_speculate_now_needs_speech():
    b = OggBuilder(HEAD)
    b.page(SILENCE[:5])
    assert opus_utt(b).speculate_now() is None


def test_timeline_counts_silence_between_pages():
    b = OggBuilder(HEAD)
    b.page(SPEECH[:10])
    b.page(SPEECH[10:20], gap_samples=500 * MS)
    utt = opus_utt(b)
    expected = (20 * SAMPLES_PER_20MS + 500 * MS) / 48000
    assert utt.full().duration_ms / 1000 == pytest.approx(expected, abs=0.02)


def test_oversize_timeline_is_rejected():
    b = OggBuilder(HEAD)
    b.page(SPEECH[:10])
    b.page(SPEECH[10:20], gap_samples=31 * 48000)
    with pytest.raises(AudioTooLong):
        opus_utt(b)


def test_oversize_packet_run_is_rejected():
    b = OggBuilder(HEAD)
    with pytest.raises(AudioTooLong):
        for _ in range(40):
            b.page(SPEECH[:50])
        opus_utt(b, max_audio_s=5.0)


def test_garbage_is_bad_audio():
    with pytest.raises(BadAudio):
        Utterance("opus", settings()).feed(b"RIFF" + bytes(64))


def l16(samples: np.ndarray) -> bytes:
    return samples.astype(">i2").tobytes()


def speech_16k() -> np.ndarray:
    dec = OpusStreamDecoder(HEAD)
    pcm = np.concatenate([dec.decode(p) for p in SPEECH])
    return pcm[::3]


def test_l16_gap_by_rms_queues_snapshot_and_odd_bytes_are_buffered():
    utt = Utterance("l16", settings())
    speech = speech_16k()
    data = l16(speech) + l16(np.zeros(16000 // 2, dtype=np.int16))  # 500 ms silence
    for i in range(0, len(data) - 1, 301):  # odd chunk size splits samples
        utt.feed(data[i : i + 301])
    utt.feed(data[(len(data) - 1) // 301 * 301 + 301 :])
    snaps = utt.take_snapshots()
    assert len(snaps) == 1 and utt.cache_valid(snaps[0])
    assert utt.full().duration_ms == pytest.approx((len(speech) + 8000) / 16, abs=2)


def test_l16_speech_after_gap_invalidates():
    utt = Utterance("l16", settings())
    speech = speech_16k()
    utt.feed(l16(speech) + l16(np.zeros(8000, dtype=np.int16)) + l16(speech))
    snaps = utt.take_snapshots()
    assert len(snaps) == 1 and not utt.cache_valid(snaps[0])
