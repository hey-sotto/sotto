# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors

import numpy as np
import pytest

from recognizer.opus import OpusDecodeError, OpusStreamDecoder, packet_samples

from .oggtools import opus_packets


def test_packet_samples_from_toc():
    # SILK wideband 20 ms, one frame: config 9, code 0
    assert packet_samples(bytes([(9 << 3) | 0]) + b"x") == 960
    # CELT fullband 10 ms, code 1 (two frames)
    assert packet_samples(bytes([(18 << 3) | 1]) + b"xx") == 960


def test_decoder_returns_48k_mono_int16_for_each_packet():
    head, packets = opus_packets("speech.opus")
    dec = OpusStreamDecoder(head)
    total = 0
    for p in packets:
        pcm = dec.decode(p)
        assert pcm.dtype == np.int16 and pcm.ndim == 1
        total += len(pcm)
    assert total == sum(packet_samples(p) for p in packets)
    assert dec.sample_rate == 48000
    assert dec.pre_skip > 0


def test_decoder_rejects_garbage():
    head, _ = opus_packets("speech.opus")
    dec = OpusStreamDecoder(head)
    with pytest.raises(OpusDecodeError):
        dec.decode(b"\xff\xff\xff\xff\xff")
