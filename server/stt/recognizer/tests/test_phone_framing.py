# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors

"""The phone's Ogg Opus framing, decoded through the recognizer's real request path.

``fixtures/phone-framed.opus`` is written by the phone's ``OggOpusWriter`` (see the fixtures
README); the app's ``PhoneFramedFixtureTest`` proves the phone still produces these exact bytes.
Here the Mac side proves it decodes them.
"""

import struct

from .conftest import OGG, URL, chunks
from .oggtools import FIXTURES, SAMPLES_PER_20MS, opus_packets, read_pages

FIXTURE = (FIXTURES / "phone-framed.opus").read_bytes()


def test_the_fixture_has_the_documented_phone_framing():
    head, packets = opus_packets("phone-framed.opus")
    assert head[:8] == b"OpusHead"
    assert head[8] == 1  # version
    assert head[9] == 1  # mono
    pre_skip, input_rate = struct.unpack("<HI", head[10:16])
    assert pre_skip == 312
    assert input_rate == 16000
    assert head[18] == 0  # mapping family 0
    pages = read_pages(FIXTURE)
    assert pages[1][1][0][:8] == b"OpusTags"
    assert FIXTURE[5] == 0x02  # first page is the beginning of stream
    last_granule = pages[-1][0]
    assert last_granule == len(packets) * SAMPLES_PER_20MS  # 48 kHz granule positions


def test_the_fixture_ends_with_an_end_of_stream_page():
    i = 0
    last_type = 0
    while i < len(FIXTURE):
        last_type = FIXTURE[i + 5]
        n = FIXTURE[i + 26]
        i += 27 + n + sum(FIXTURE[i + 27 : i + 27 + n])
    assert last_type & 0x04


async def test_the_recognizer_decodes_what_the_phone_sends(client, engine):
    _, packets = opus_packets("phone-framed.opus")
    r = await client.post(
        URL + "?response_format=verbose_json", content=chunks(FIXTURE), headers=OGG
    )
    assert r.status_code == 200
    body = r.json()
    assert body["text"] == engine.text
    n_samples, rate = engine.calls[0]
    assert rate == 48000
    assert n_samples == len(packets) * SAMPLES_PER_20MS - 312  # pre-skip is trimmed
    assert abs(body["duration"] - n_samples / 48000) < 0.001
