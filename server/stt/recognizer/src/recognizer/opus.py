# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors

"""In-memory Opus packet decoding through PyAV (bundled FFmpeg, libopus).

One ``OpusStreamDecoder`` decodes one stream, packet by packet, to 48 kHz mono int16
PCM. Nothing is written to disk and no payload is logged.
"""

from __future__ import annotations

import struct

import av
import numpy as np
from av.error import FFmpegError

OPUS_RATE = 48000


class OpusDecodeError(ValueError):
    """A packet or the stream header could not be decoded."""


def packet_samples(packet: bytes) -> int:
    """Return the number of 48 kHz samples a packet spans, read from its TOC byte."""
    if not packet:
        raise OpusDecodeError("empty opus packet")
    toc = packet[0]
    config = toc >> 3
    if config < 12:
        frame = (480, 960, 1920, 2880)[config & 3]
    elif config < 16:
        frame = 480 if config & 1 == 0 else 960
    else:
        frame = (120, 240, 480, 960)[config & 3]
    code = toc & 3
    if code == 0:
        frames = 1
    elif code in (1, 2):
        frames = 2
    else:
        if len(packet) < 2:
            raise OpusDecodeError("truncated opus packet")
        frames = packet[1] & 0x3F
    return frame * frames


class OpusStreamDecoder:
    """Decodes the audio packets of one Ogg Opus stream to mono int16 at 48 kHz."""

    sample_rate = OPUS_RATE

    def __init__(self, head: bytes) -> None:
        """Arguments:
        head: The ``OpusHead`` packet of the stream.
        """
        if len(head) < 19 or not head.startswith(b"OpusHead"):
            raise OpusDecodeError("bad opus head")
        if head[9] != 1:
            raise OpusDecodeError("only mono opus is accepted")
        self.pre_skip: int = struct.unpack("<H", head[10:12])[0]
        ctx = av.CodecContext.create("libopus", "r")
        ctx.sample_rate = OPUS_RATE
        ctx.layout = "mono"
        self._ctx = ctx

    def decode(self, packet: bytes) -> np.ndarray:
        """Decode one packet and return its samples as a 1-D int16 array."""
        try:
            packet_samples(packet)
            frames = self._ctx.decode(av.Packet(packet))
        except FFmpegError as exc:
            raise OpusDecodeError("opus packet failed to decode") from exc
        if not frames:
            return np.zeros(0, dtype=np.int16)
        parts = [f.to_ndarray().reshape(-1).astype(np.int16, copy=False) for f in frames]
        return np.concatenate(parts)
