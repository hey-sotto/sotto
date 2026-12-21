# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors

"""Incremental Ogg demuxer for a single logical Opus stream.

Bytes are fed as they arrive off the wire. Packets come out only when their page is
complete, and the last packet of each page carries that page's granule position. Nothing
touches disk and no payload is ever logged.
"""

from __future__ import annotations

import struct
from dataclasses import dataclass

_CAPTURE = b"OggS"
_HEADER_LEN = 27
# Hard bound on buffered undecoded bytes so a hostile body cannot grow the buffer.
_MAX_PENDING = 1 << 20


class OggError(ValueError):
    """The byte stream is not a well formed Ogg stream."""


@dataclass(frozen=True, slots=True)
class OggPacket:
    """One Ogg packet. ``granule`` is set on the last packet completed by a page."""

    data: bytes
    granule: int | None = None


class OggDemuxer:
    """Splits an Ogg byte stream into packets, one logical stream, in memory."""

    def __init__(self) -> None:
        self._buf = bytearray()
        self._partial = bytearray()
        self._packets_seen = 0
        self._tags_skipped = False
        self.head: bytes | None = None

    def feed(self, chunk: bytes) -> list[OggPacket]:
        """Consume ``chunk`` and return the audio packets of every page it completed.

        The ``OpusHead`` packet is kept on ``head`` and the ``OpusTags`` packet is
        dropped, so only audio packets are returned.
        """
        self._buf += chunk
        out: list[OggPacket] = []
        while True:
            if len(self._buf) >= 4 and bytes(self._buf[:4]) != _CAPTURE:
                raise OggError("not an ogg stream")
            if len(self._buf) < _HEADER_LEN:
                break
            nseg = self._buf[26]
            table_end = _HEADER_LEN + nseg
            if len(self._buf) < table_end:
                break
            lacing = bytes(self._buf[_HEADER_LEN:table_end])
            body_len = sum(lacing)
            if len(self._buf) < table_end + body_len:
                break
            granule = struct.unpack("<q", bytes(self._buf[6:14]))[0]
            body = bytes(self._buf[table_end : table_end + body_len])
            del self._buf[: table_end + body_len]
            out.extend(self._page(lacing, body, granule))
        if len(self._buf) > _MAX_PENDING:
            raise OggError("ogg page too large")
        return out

    def _page(self, lacing: bytes, body: bytes, granule: int) -> list[OggPacket]:
        packets: list[bytes] = []
        pos = 0
        for lace in lacing:
            self._partial += body[pos : pos + lace]
            pos += lace
            if lace < 255:
                packets.append(bytes(self._partial))
                self._partial.clear()
        audio: list[bytes] = []
        for pkt in packets:
            if self.head is None:
                if not pkt.startswith(b"OpusHead"):
                    raise OggError("not an opus stream")
                self.head = pkt
            elif not self._tags_skipped:
                if not pkt.startswith(b"OpusTags"):
                    raise OggError("missing opus tags")
                self._tags_skipped = True
            else:
                audio.append(pkt)
        result = [OggPacket(p) for p in audio]
        if result and granule >= 0:
            result[-1] = OggPacket(result[-1].data, granule)
        return result
