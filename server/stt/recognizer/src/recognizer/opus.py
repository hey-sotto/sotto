# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors

"""In-memory Opus packet decoding through libopus, called with ``ctypes``.

One ``OpusStreamDecoder`` decodes one stream, packet by packet, to 48 kHz mono int16
PCM. Nothing is written to disk, nothing is downloaded and no payload is logged.

libopus (BSD-3-Clause) is the only codec library the service needs. ``load_libopus``
finds it in a fixed order and fails loudly when it cannot.
"""

from __future__ import annotations

import contextlib
import ctypes
import ctypes.util
import functools
import os
import struct
import sys
import threading
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path

import numpy as np

OPUS_RATE = 48000
# The longest frame an Opus packet may span is 120 ms (RFC 6716 section 3.2.5).
MAX_PACKET_SAMPLES = OPUS_RATE * 120 // 1000
# 48 frames of 1275 bytes: the most a valid code 3 packet can carry.
MAX_PACKET_BYTES = 1275 * 48
LIBOPUS_ENV = "SOTTO_RECOGNIZER_LIBOPUS"
_BUNDLED_NAMES = ("libopus.dylib", "libopus.0.dylib", "libopus.so.0", "opus.dll")


class OpusDecodeError(ValueError):
    """A packet or the stream header could not be decoded."""


class LibopusUnavailable(RuntimeError):
    """libopus could not be loaded. The service reports 503 until it can."""


def _frozen_dirs() -> list[Path]:
    """Directories next to a frozen (PyInstaller) executable that may hold libopus."""
    if not getattr(sys, "frozen", False):
        return []
    dirs = [Path(sys.executable).resolve().parent]
    bundle = getattr(sys, "_MEIPASS", None)
    if bundle:
        dirs.append(Path(bundle))
    return dirs


def _bind(lib: ctypes.CDLL) -> ctypes.CDLL:
    lib.opus_decoder_create.argtypes = [ctypes.c_int32, ctypes.c_int, ctypes.POINTER(ctypes.c_int)]
    lib.opus_decoder_create.restype = ctypes.c_void_p
    lib.opus_decoder_destroy.argtypes = [ctypes.c_void_p]
    lib.opus_decoder_destroy.restype = None
    lib.opus_decode.argtypes = [
        ctypes.c_void_p,
        ctypes.c_char_p,
        ctypes.c_int32,
        ctypes.POINTER(ctypes.c_int16),
        ctypes.c_int,
        ctypes.c_int,
    ]
    lib.opus_decode.restype = ctypes.c_int
    return lib


def load_libopus(
    env: Mapping[str, str] | None = None,
    *,
    frozen_dirs: Sequence[Path] | None = None,
    finder: Callable[[str], str | None] = ctypes.util.find_library,
) -> ctypes.CDLL:
    """Load libopus. Resolution order, first hit wins, no silent fallback past a failure:

    1. ``SOTTO_RECOGNIZER_LIBOPUS``, an explicit path. If it is set and does not load,
       that is the error; the later steps are not tried.
    2. A ``libopus`` file next to the frozen executable (what the Mac app bundle ships).
    3. ``ctypes.util.find_library("opus")``.

    Arguments:
        env: Environment to read; ``os.environ`` when omitted.
        frozen_dirs: Directories to search for a bundled copy; the frozen executable's own
            when omitted (none outside a frozen build).
        finder: The system library search, injectable for tests.

    Raises:
        LibopusUnavailable: libopus was not found or would not load.
    """
    e = os.environ if env is None else env
    explicit = e.get(LIBOPUS_ENV)
    if explicit:
        return _open(explicit, f"{LIBOPUS_ENV}={explicit}")
    for directory in _frozen_dirs() if frozen_dirs is None else frozen_dirs:
        for name in _BUNDLED_NAMES:
            candidate = Path(directory) / name
            if candidate.is_file():
                return _open(str(candidate), "the bundled copy")
    found = finder("opus")
    if found:
        return _open(found, "the system copy")
    raise LibopusUnavailable(
        f"libopus not found. Set {LIBOPUS_ENV} to its path, ship it next to the "
        "executable, or install it on the system library path."
    )


def _open(path: str, what: str) -> ctypes.CDLL:
    try:
        return _bind(ctypes.CDLL(path))
    except (OSError, AttributeError) as exc:
        raise LibopusUnavailable(f"libopus failed to load from {what}") from exc


@functools.cache
def get_libopus() -> ctypes.CDLL:
    """The process-wide libopus handle (loaded once). Raises ``LibopusUnavailable``."""
    return load_libopus()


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
    """Decodes the audio packets of one Ogg Opus stream to mono int16 at 48 kHz.

    One decoder belongs to one request. A lock makes a stray cross-thread call or a
    ``close`` during a decode safe, but decoders are never shared on purpose.
    """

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
        self._lib = get_libopus()
        self._lock = threading.Lock()
        self._out = (ctypes.c_int16 * MAX_PACKET_SAMPLES)()
        err = ctypes.c_int(0)
        handle = self._lib.opus_decoder_create(OPUS_RATE, 1, ctypes.byref(err))
        if not handle or err.value != 0:
            raise OpusDecodeError("opus decoder could not be created")
        self._handle: int | None = handle

    def decode(self, packet: bytes) -> np.ndarray:
        """Decode one packet and return its samples as a 1-D int16 array."""
        if len(packet) > MAX_PACKET_BYTES:
            raise OpusDecodeError("opus packet too large")
        if packet_samples(packet) > MAX_PACKET_SAMPLES:
            raise OpusDecodeError("opus packet longer than 120 ms")
        with self._lock:
            if self._handle is None:
                raise OpusDecodeError("opus decoder is closed")
            n = self._lib.opus_decode(
                self._handle, packet, len(packet), self._out, MAX_PACKET_SAMPLES, 0
            )
            if n < 0:
                raise OpusDecodeError("opus packet failed to decode")
            return np.ctypeslib.as_array(self._out)[:n].copy()

    def close(self) -> None:
        """Free the native decoder. Safe to call more than once."""
        with self._lock:
            handle, self._handle = self._handle, None
        if handle:
            self._lib.opus_decoder_destroy(handle)

    def __del__(self) -> None:
        # At interpreter shutdown the library may be gone; the OS reclaims the memory.
        with contextlib.suppress(Exception):
            self.close()
