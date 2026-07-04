# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Fuse per-sentence Ogg/Opus streams into one continuous downlink bitstream.

The voice loop synthesizes a reply one sentence at a time (audio.md section 7), and
each Kokoro ``response_format="opus"`` call returns a complete, self-contained
Ogg/Opus bitstream: its own ``OpusHead`` and ``OpusTags`` header pages, its own
bitstream serial number, and a granule position that restarts at 0. Concatenating
those streams raw yields a *chained* Ogg stream with a fresh ``OpusHead`` appearing
mid-body for every sentence after the first, which a single-stream Opus decoder
feeding ``AudioTrack``/``MediaCodec`` on the phone typically chokes on (audio.md
section 6.2 requires the header pages first and "one continuous downlink").

:class:`OggOpusConcatenator` rewrites the per-sentence streams into a single logical
bitstream on the fly:

- The first sentence's ``OpusHead``/``OpusTags`` pages are emitted once, at the head
  of the downlink; every later sentence's header pages (granule 0) are dropped.
- Every page is rewritten to the first stream's serial number so the whole downlink
  is one logical bitstream.
- Page sequence numbers are renumbered continuously across the whole turn.
- Granule positions are made monotonic by adding a running offset (each sentence's
  timeline is shifted past the previous sentence's last granule), so downlink timing
  is continuous rather than restarting every sentence.
- Exactly one ``EOS`` page terminates the whole downlink, not one per sentence: the
  end-of-stream page of each sentence is held and re-emitted with its ``EOS`` flag
  cleared once the next sentence follows, and kept only on the final flush.

The rewriter is defensive about non-Ogg input: if the first bytes of a turn are not
the ``OggS`` capture pattern (for example a scripted test synthesizer that emits
opaque stand-in bytes rather than real Opus), it forwards every byte unchanged. Real
Kokoro output is always well-formed Ogg, so that branch is a test and robustness
affordance, not a production path.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass

# Ogg page capture pattern and the fixed 27-byte header prefix that precedes the
# segment table (RFC 3533 section 6). ``OggS`` then a one-byte stream-structure
# version that is always 0.
_CAPTURE_PATTERN = b"OggS"
_HEADER_FIXED_LEN = 27

# Header-type flags (RFC 3533 section 6): a continued packet, the beginning of the
# logical stream, and the end of it. Continuation must be preserved verbatim; BOS
# and EOS are rewritten so the fused downlink is one logical stream.
_FLAG_CONTINUED = 0x01
_FLAG_BOS = 0x02
_FLAG_EOS = 0x04

# A granule position of all-ones (-1 as a signed 64-bit value) marks a page on which
# no packet completes (RFC 3533 section 6). Such a page carries no timeline of its
# own, so its granule is passed through untouched rather than offset.
_GRANULE_NONE = 0xFFFFFFFFFFFFFFFF

_CRC_POLY = 0x04C11DB7


def _make_crc_table() -> tuple[int, ...]:
    """Build the Ogg framing CRC-32 lookup table (RFC 3533 section 6).

    The Ogg CRC is a non-reflected CRC-32 with the ``0x04c11db7`` polynomial, a zero
    initial value, and no final XOR, distinct from the reflected zlib CRC-32.

    Returns:
        A 256-entry lookup table keyed by the top CRC byte.
    """
    table: list[int] = []
    for index in range(256):
        remainder = index << 24
        for _ in range(8):
            if remainder & 0x80000000:
                remainder = ((remainder << 1) ^ _CRC_POLY) & 0xFFFFFFFF
            else:
                remainder = (remainder << 1) & 0xFFFFFFFF
        table.append(remainder)
    return tuple(table)


_CRC_TABLE = _make_crc_table()


def _ogg_crc(data: bytes) -> int:
    """Compute the Ogg framing CRC-32 over a whole page (CRC field zeroed).

    Arguments:
        data: The full page bytes with the four CRC bytes set to zero.

    Returns:
        The 32-bit checksum to write into the page's CRC field.
    """
    crc = 0
    for byte in data:
        crc = ((crc << 8) & 0xFFFFFFFF) ^ _CRC_TABLE[((crc >> 24) & 0xFF) ^ byte]
    return crc


@dataclass(slots=True)
class _Page:
    """One parsed Ogg page, minus the fields the concatenator rewrites.

    ``header_type`` retains the continuation bit but its BOS/EOS bits are recomputed
    on emit. ``granule`` is the raw unsigned 64-bit value from the wire; the emit
    step applies the running offset and picks the serial and sequence number.

    Arguments:
        header_type: The raw header-type flag byte from the source page.
        granule: The raw unsigned 64-bit granule position from the source page.
        serial: The source page's bitstream serial number.
        segment_table: The page's segment-table bytes, copied verbatim.
        body: The page payload (the concatenated segments), copied verbatim.
    """

    header_type: int
    granule: int
    serial: int
    segment_table: bytes
    body: bytes


def _serialize_page(
    *, header_type: int, granule: int, serial: int, sequence: int, segment_table: bytes, body: bytes
) -> bytes:
    """Serialize one Ogg page, computing its framing CRC.

    Arguments:
        header_type: The final header-type flag byte (BOS/EOS already decided).
        granule: The final unsigned 64-bit granule position.
        serial: The unified bitstream serial number.
        sequence: The continuous page sequence number.
        segment_table: The page's segment-table bytes.
        body: The page payload.

    Returns:
        The complete page bytes with a valid CRC.
    """
    header = bytearray()
    header += _CAPTURE_PATTERN
    header.append(0)
    header.append(header_type)
    header += granule.to_bytes(8, "little")
    header += serial.to_bytes(4, "little")
    header += sequence.to_bytes(4, "little")
    header += b"\x00\x00\x00\x00"  # CRC placeholder, filled in below.
    header.append(len(segment_table))
    header += segment_table
    page = bytes(header) + body
    crc = _ogg_crc(page)
    return page[:22] + crc.to_bytes(4, "little") + page[26:]


class OggOpusConcatenator:
    """Rewrite per-sentence Ogg/Opus streams into one continuous downlink.

    Usage is one instance per turn. For each synthesized sentence call
    :meth:`begin_sentence` (which flushes the previous sentence's held end page), then
    :meth:`feed` with the sentence's Opus bytes as they stream in, and once the whole
    reply is synthesized call :meth:`finish`. Every method yields the rewritten bytes
    to forward to the downlink, in order.
    """

    def __init__(self) -> None:
        self._buffer = bytearray()
        self._raw: bool | None = None  # None until the first bytes decide the mode.
        self._serial: int | None = None
        self._next_sequence = 0
        self._sentence_index = -1
        self._granule_offset = 0
        self._max_granule = 0
        # The EOS page of the current sentence, withheld so its EOS flag can be
        # cleared if another sentence follows and kept only on the final flush.
        self._pending_end: _Page | None = None

    def begin_sentence(self) -> Iterator[bytes]:
        """Start a new sentence's stream, flushing the previous sentence's tail.

        The previous sentence's end page is emitted here (with its EOS flag cleared,
        since more audio follows) so the downlink never carries a mid-stream EOS.

        Yields:
            The previous sentence's held end page, if any, rewritten without EOS.
        """
        if self._pending_end is not None:
            yield self._emit(self._pending_end, eos=False)
            self._pending_end = None
        self._sentence_index += 1
        # Each sentence's granule timeline restarts at 0 on the wire; shift it past
        # everything emitted so far so the fused downlink advances monotonically.
        self._granule_offset = self._max_granule
        self._buffer.clear()

    def feed(self, data: bytes) -> Iterator[bytes]:
        """Consume a chunk of the current sentence's Opus stream.

        Arguments:
            data: The next bytes from the synthesizer for this sentence.

        Yields:
            Rewritten downlink bytes for every complete page the chunk completed.
        """
        if self._raw is None:
            self._buffer += data
            if len(self._buffer) < len(_CAPTURE_PATTERN):
                return
            if bytes(self._buffer[: len(_CAPTURE_PATTERN)]) != _CAPTURE_PATTERN:
                self._raw = True
                yield bytes(self._buffer)
                self._buffer.clear()
                return
            self._raw = False
            data = b""  # The buffer already holds the bytes; parse below.
        if self._raw:
            yield data
            return

        self._buffer += data
        for page in self._take_pages():
            yield from self._handle_page(page)

    def finish(self) -> Iterator[bytes]:
        """Flush the final held page, keeping its EOS flag to end the downlink.

        Yields:
            The final sentence's end page, if any, with EOS set.
        """
        if self._pending_end is not None:
            yield self._emit(self._pending_end, eos=True)
            self._pending_end = None

    def _take_pages(self) -> Iterator[_Page]:
        """Extract every complete page currently buffered, leaving any remainder."""
        while True:
            page = self._parse_one()
            if page is None:
                return
            yield page

    def _parse_one(self) -> _Page | None:
        """Parse one complete page off the front of the buffer, or None if partial."""
        buffer = self._buffer
        if len(buffer) < _HEADER_FIXED_LEN:
            return None
        if bytes(buffer[:4]) != _CAPTURE_PATTERN:
            # Resync defensively: drop a byte and retry rather than spin forever on
            # corruption. Well-formed Kokoro output never reaches this branch.
            del buffer[0]
            return self._parse_one()
        segment_count = buffer[26]
        table_end = _HEADER_FIXED_LEN + segment_count
        if len(buffer) < table_end:
            return None
        segment_table = bytes(buffer[_HEADER_FIXED_LEN:table_end])
        body_len = sum(segment_table)
        page_end = table_end + body_len
        if len(buffer) < page_end:
            return None
        header_type = buffer[5]
        granule = int.from_bytes(buffer[6:14], "little")
        serial = int.from_bytes(buffer[14:18], "little")
        body = bytes(buffer[table_end:page_end])
        del buffer[:page_end]
        return _Page(
            header_type=header_type,
            granule=granule,
            serial=serial,
            segment_table=segment_table,
            body=body,
        )

    def _handle_page(self, page: _Page) -> Iterator[bytes]:
        """Rewrite one parsed page into the fused stream, or drop a redundant header."""
        if self._serial is None:
            # Anchor the whole downlink to the first stream's serial number.
            self._serial = page.serial
        # Drop every header page of a sentence after the first: its OpusHead/OpusTags
        # carry granule 0 (and the OpusHead page carries BOS), and the fused stream
        # keeps only the first sentence's headers.
        is_header = page.granule == 0 or bool(page.header_type & _FLAG_BOS)
        if self._sentence_index > 0 and is_header:
            return
        # An EOS page is withheld: whether it truly ends the downlink is only known
        # at the next begin_sentence (no, clear it) or at finish (yes, keep it).
        if page.header_type & _FLAG_EOS:
            if self._pending_end is not None:
                yield self._emit(self._pending_end, eos=False)
            self._pending_end = page
            return
        if self._pending_end is not None:
            # A non-end page after a held end page (should not happen within a valid
            # single stream); emit the held one first to preserve order.
            yield self._emit(self._pending_end, eos=False)
            self._pending_end = None
        yield self._emit(page, eos=False)

    def _emit(self, page: _Page, *, eos: bool) -> bytes:
        """Assign the unified serial, granule offset, and sequence, then serialize."""
        if page.granule == _GRANULE_NONE:
            granule = _GRANULE_NONE
        else:
            granule = page.granule + self._granule_offset
            self._max_granule = max(self._max_granule, granule)
        header_type = page.header_type & _FLAG_CONTINUED
        # Only the very first emitted page of the whole downlink keeps BOS.
        if self._next_sequence == 0 and page.header_type & _FLAG_BOS:
            header_type |= _FLAG_BOS
        if eos:
            header_type |= _FLAG_EOS
        serial = self._serial if self._serial is not None else 0
        sequence = self._next_sequence
        self._next_sequence += 1
        return _serialize_page(
            header_type=header_type,
            granule=granule,
            serial=serial,
            sequence=sequence,
            segment_table=page.segment_table,
            body=page.body,
        )
