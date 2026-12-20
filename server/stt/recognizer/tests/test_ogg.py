# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors

from recognizer.ogg import OggDemuxer

from .oggtools import FIXTURES, opus_packets


def test_demuxer_yields_head_and_all_packets_fed_in_odd_chunks():
    data = (FIXTURES / "speech.opus").read_bytes()
    _, expected = opus_packets("speech.opus")
    demux = OggDemuxer()
    got = []
    for i in range(0, len(data), 37):
        got.extend(demux.feed(data[i : i + 37]))
    assert demux.head is not None and demux.head.startswith(b"OpusHead")
    assert [p.data for p in got] == expected
    assert got[-1].granule is not None and got[-1].granule > 0


def test_demuxer_rejects_non_ogg_bytes():
    import pytest

    from recognizer.ogg import OggError

    with pytest.raises(OggError):
        OggDemuxer().feed(b"RIFF" + bytes(40))
