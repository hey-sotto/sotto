# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Unit tests for the Ogg/Opus downlink concatenator (audio.md section 6.2).

These build synthetic but structurally valid Ogg pages and assert that fusing the
per-sentence streams the way the voice loop does yields one continuous logical
bitstream: a single ``OpusHead``, one bitstream serial, continuous page sequence
numbers, monotonic granule positions, exactly one end-of-stream page, and a valid
framing CRC on every emitted page.
"""

from __future__ import annotations

from orchestrator.ogg import OggOpusConcatenator, _ogg_crc

_CAPTURE = b"OggS"
_FLAG_BOS = 0x02
_FLAG_EOS = 0x04


def _build_page(
    *, header_type: int, granule: int, serial: int, sequence: int, body: bytes
) -> bytes:
    """Build one lacing-valid Ogg page with a correct CRC for the tests."""
    # A minimal segment table: as many 255 lacing values as needed plus a final
    # short value, so the segments sum to len(body).
    segments = bytearray()
    remaining = len(body)
    while remaining >= 255:
        segments.append(255)
        remaining -= 255
    segments.append(remaining)
    header = bytearray()
    header += _CAPTURE
    header.append(0)
    header.append(header_type)
    header += (granule & 0xFFFFFFFFFFFFFFFF).to_bytes(8, "little")
    header += serial.to_bytes(4, "little")
    header += sequence.to_bytes(4, "little")
    header += b"\x00\x00\x00\x00"
    header.append(len(segments))
    header += segments
    page = bytes(header) + body
    crc = _ogg_crc(page)
    return page[:22] + crc.to_bytes(4, "little") + page[26:]


def _sentence_stream(*, serial: int, audio_granules: list[int], body_tag: bytes) -> list[bytes]:
    """Build a self-contained Opus stream: OpusHead, OpusTags, then audio pages.

    The final audio page carries EOS, exactly as a standalone Kokoro opus render
    would, so concatenating several of these reproduces the chained-stream defect.
    """
    pages = [
        _build_page(
            header_type=_FLAG_BOS, granule=0, serial=serial, sequence=0, body=b"OpusHead" + body_tag
        ),
        _build_page(
            header_type=0, granule=0, serial=serial, sequence=1, body=b"OpusTags" + body_tag
        ),
    ]
    for index, granule in enumerate(audio_granules):
        eos = _FLAG_EOS if index == len(audio_granules) - 1 else 0
        pages.append(
            _build_page(
                header_type=eos,
                granule=granule,
                serial=serial,
                sequence=2 + index,
                body=b"audio" + body_tag + bytes([index]),
            )
        )
    return pages


def _iter_pages(stream: bytes) -> list[dict[str, int | bytes]]:
    """Parse a fused stream back into a list of page field dicts for assertions."""
    pages: list[dict[str, int | bytes]] = []
    pos = 0
    while pos < len(stream):
        assert stream[pos : pos + 4] == _CAPTURE
        segment_count = stream[pos + 26]
        table = stream[pos + 27 : pos + 27 + segment_count]
        body_len = sum(table)
        end = pos + 27 + segment_count + body_len
        page = stream[pos:end]
        # The CRC must validate (recomputed with the CRC field zeroed).
        zeroed = page[:22] + b"\x00\x00\x00\x00" + page[26:]
        assert _ogg_crc(zeroed) == int.from_bytes(page[22:26], "little")
        pages.append(
            {
                "header_type": page[5],
                "granule": int.from_bytes(page[6:14], "little"),
                "serial": int.from_bytes(page[14:18], "little"),
                "sequence": int.from_bytes(page[18:22], "little"),
                "body": page[27 + segment_count :],
            }
        )
        pos = end
    return pages


def _fuse(streams: list[list[bytes]]) -> bytes:
    """Drive the concatenator over several sentence streams, one chunk per page."""
    concat = OggOpusConcatenator()
    out = bytearray()
    for stream in streams:
        for chunk in concat.begin_sentence():
            out += chunk
        for page in stream:
            for chunk in concat.feed(page):
                out += chunk
    for chunk in concat.finish():
        out += chunk
    return bytes(out)


def test_single_sentence_passes_through_intact() -> None:
    stream = _sentence_stream(serial=111, audio_granules=[960, 1920], body_tag=b"A")
    fused = _fuse([stream])
    pages = _iter_pages(fused)
    # One OpusHead, one OpusTags, two audio pages: nothing dropped, nothing added.
    assert len(pages) == 4
    assert pages[0]["body"].startswith(b"OpusHead")
    assert pages[1]["body"].startswith(b"OpusTags")
    # Exactly one EOS page and it is the last.
    eos_flags = [bool(int(p["header_type"]) & _FLAG_EOS) for p in pages]
    assert eos_flags == [False, False, False, True]


def test_two_sentences_fuse_into_one_logical_stream() -> None:
    first = _sentence_stream(serial=111, audio_granules=[960, 1920], body_tag=b"A")
    second = _sentence_stream(serial=222, audio_granules=[480, 2400], body_tag=b"B")
    fused = _fuse([first, second])
    pages = _iter_pages(fused)

    # Only the first sentence's header pages survive: one OpusHead total.
    opus_heads = [p for p in pages if p["body"].startswith(b"OpusHead")]
    opus_tags = [p for p in pages if p["body"].startswith(b"OpusTags")]
    assert len(opus_heads) == 1
    assert len(opus_tags) == 1

    # Exactly one BOS page and it is first; exactly one EOS page and it is last.
    bos_pages = [i for i, p in enumerate(pages) if int(p["header_type"]) & _FLAG_BOS]
    eos_pages = [i for i, p in enumerate(pages) if int(p["header_type"]) & _FLAG_EOS]
    assert bos_pages == [0]
    assert eos_pages == [len(pages) - 1]

    # One unified serial across the whole downlink.
    serials = {int(p["serial"]) for p in pages}
    assert serials == {111}

    # Continuous page sequence numbers 0..N-1.
    assert [int(p["sequence"]) for p in pages] == list(range(len(pages)))

    # Granule positions are strictly monotonic and the second sentence's timeline is
    # shifted past the first's last granule (1920 + {480, 2400}).
    granules = [int(p["granule"]) for p in pages]
    assert granules == sorted(granules)
    assert granules[-1] == 1920 + 2400


def test_non_ogg_bytes_pass_through_unchanged() -> None:
    # A scripted synthesizer that emits opaque stand-in bytes (not real Ogg) must be
    # forwarded verbatim so the fused-turn plumbing still works in tests.
    concat = OggOpusConcatenator()
    out = bytearray()
    for chunk in concat.begin_sentence():
        out += chunk
    for chunk in concat.feed(b"OpusHead"):
        out += chunk
    for chunk in concat.feed(b"audio-bytes"):
        out += chunk
    for chunk in concat.finish():
        out += chunk
    assert bytes(out) == b"OpusHeadaudio-bytes"


def test_pages_split_across_feed_chunks_are_reassembled() -> None:
    stream = _sentence_stream(serial=7, audio_granules=[960], body_tag=b"Z")
    joined = b"".join(stream)
    concat = OggOpusConcatenator()
    out = bytearray()
    for chunk in concat.begin_sentence():
        out += chunk
    # Feed one byte at a time so no page boundary aligns with a chunk boundary.
    for byte in joined:
        for chunk in concat.feed(bytes([byte])):
            out += chunk
    for chunk in concat.finish():
        out += chunk
    pages = _iter_pages(bytes(out))
    assert len(pages) == 3
    assert pages[0]["body"].startswith(b"OpusHead")
