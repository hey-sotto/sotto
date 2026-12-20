# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors

"""Test helpers: build Ogg/Opus streams from raw Opus packets."""

from __future__ import annotations

import struct
from pathlib import Path

FIXTURES = Path(__file__).parent / "fixtures"
SAMPLES_PER_20MS = 960


def _page(serial: int, seq: int, granule: int, flags: int, packets: list[bytes]) -> bytes:
    lacing: list[int] = []
    for p in packets:
        n = len(p)
        lacing.extend([255] * (n // 255))
        lacing.append(n % 255)
    header = b"OggS" + struct.pack("<BBqIIIB", 0, flags, granule, serial, seq, 0, len(lacing))
    return header + bytes(lacing) + b"".join(packets)


def read_pages(data: bytes) -> list[tuple[int, list[bytes]]]:
    """Split an Ogg file into (granule, packets) per page (no continuation across pages)."""
    out = []
    i = 0
    while i < len(data):
        granule = struct.unpack("<q", data[i + 6 : i + 14])[0]
        n = data[i + 26]
        lacing = data[i + 27 : i + 27 + n]
        pos = i + 27 + n
        packets, cur = [], b""
        for lace in lacing:
            cur += data[pos : pos + lace]
            pos += lace
            if lace < 255:
                packets.append(cur)
                cur = b""
        out.append((granule, packets))
        i = pos
    return out


def opus_packets(name: str) -> tuple[bytes, list[bytes]]:
    """Return (OpusHead, audio packets) of a fixture file."""
    pages = read_pages((FIXTURES / name).read_bytes())
    head = pages[0][1][0]
    audio = [p for _, pk in pages[2:] for p in pk]
    return head, audio


class OggBuilder:
    """Builds an Ogg/Opus byte stream. ``add`` takes (packet, gap_samples_before)."""

    def __init__(self, head: bytes, serial: int = 7) -> None:
        self.serial = serial
        self.seq = 0
        self.granule = 0
        self.pre_skip = struct.unpack("<H", head[10:12])[0]
        self.chunks: list[bytes] = []
        self._emit(0, 2, [head])
        self._emit(0, 0, [b"OpusTags" + struct.pack("<I", 0) + struct.pack("<I", 0)])

    def _emit(self, granule: int, flags: int, packets: list[bytes]) -> None:
        self.chunks.append(_page(self.serial, self.seq, granule, flags, packets))
        self.seq += 1

    def page(self, packets: list[bytes], gap_samples: int = 0, eos: bool = False) -> bytes:
        """Append one page; ``gap_samples`` of 48 kHz silence precede it (DTX gap)."""
        self.granule += gap_samples + SAMPLES_PER_20MS * len(packets)
        self._emit(self.granule + self.pre_skip, 4 if eos else 0, packets)
        return self.chunks[-1]

    def bytes(self) -> bytes:
        return b"".join(self.chunks)
