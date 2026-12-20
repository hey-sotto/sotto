# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors

"""One in-memory utterance: timeline, PCM buffer and the speculative decode rule.

This is the pure core of audio.md section 12.3. It never decodes speech itself. It
accumulates PCM from the request body, keeps a timeline in samples (silence between
Opus packets counted as elapsed time), and decides when a snapshot of the PCM so far
should be decoded speculatively. A snapshot stays valid only while no speech-bearing
packet arrives after it. The rule never ends or shortens an utterance.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

import numpy as np

from recognizer.config import Settings
from recognizer.ogg import OggDemuxer, OggError
from recognizer.opus import OpusDecodeError, OpusStreamDecoder, packet_samples

Kind = Literal["opus", "l16"]
_L16_RATE = 16000
_L16_BLOCK = 320  # 20 ms at 16 kHz


class BadAudio(ValueError):
    """The body is not decodable audio (maps to 422)."""


class AudioTooLong(ValueError):
    """The audio exceeds the hard cap (maps to 413)."""


@dataclass(frozen=True, slots=True)
class Snapshot:
    """A copy of the PCM received so far, tagged with the speech epoch it covers."""

    samples: np.ndarray
    rate: int
    epoch: int

    @property
    def duration_ms(self) -> float:
        return len(self.samples) * 1000.0 / self.rate


def _rms(pcm: np.ndarray) -> float:
    if len(pcm) == 0:
        return 0.0
    return float(np.sqrt(np.mean(pcm.astype(np.float64) ** 2)))


class Utterance:
    """Accumulates one request body into PCM and tracks the speculative-decode state."""

    def __init__(self, kind: Kind, settings: Settings) -> None:
        self._s = settings
        self.kind = kind
        self.rate = 48000 if kind == "opus" else _L16_RATE
        self._chunks: list[np.ndarray] = []
        self._n = 0
        self._cap = int(settings.max_audio_s * self.rate)
        self._gap = settings.speculative_gap_ms * self.rate // 1000
        self._epoch = 0
        self._speech_end = -1
        self._spec_epoch = -1
        self._ready: list[Snapshot] = []
        self._demux = OggDemuxer() if kind == "opus" else None
        self._decoder: OpusStreamDecoder | None = None
        self._skip = 0
        self._pending: list[bytes] = []
        self._tail = b""  # odd byte or partial block of L16

    @property
    def epoch(self) -> int:
        """Counts speech-bearing packets seen so far."""
        return self._epoch

    @property
    def speech_seen(self) -> bool:
        return self._epoch > 0

    def feed(self, chunk: bytes) -> None:
        """Consume body bytes. May queue snapshots; raises BadAudio or AudioTooLong."""
        if self._demux is not None:
            try:
                for pkt in self._demux.feed(chunk):
                    self._pending.append(pkt.data)
                    if pkt.granule is not None:
                        self._page(self._pending, pkt.granule)
                        self._pending = []
                if self._pending:
                    # A page without a granule position: no timeline info, go sequential.
                    self._page(self._pending, None)
                    self._pending = []
            except (OggError, OpusDecodeError) as exc:
                raise BadAudio("undecodable opus stream") from exc
        else:
            self._l16(chunk)

    # -- opus ---------------------------------------------------------------------------

    def _page(self, packets: list[bytes], granule: int | None) -> None:
        assert self._demux is not None
        if self._decoder is None:
            if self._demux.head is None:
                raise BadAudio("missing opus head")
            self._decoder = OpusStreamDecoder(self._demux.head)
            self._skip = self._decoder.pre_skip
        durations = [packet_samples(p) for p in packets]
        end = None if granule is None else granule - self._decoder.pre_skip
        start = self._n if end is None else end - sum(durations)
        for pkt, dur in zip(packets, durations, strict=True):
            if start > self._n:
                pad = start - self._n
                if self._n + pad > self._cap:
                    raise AudioTooLong("audio exceeds the cap")
                self._append(np.zeros(pad, dtype=np.int16))
            self._check(self._n)
            pcm = self._decoder.decode(pkt)
            speech = len(pkt) > self._s.dtx_update_bytes and _rms(pcm) >= self._s.rms_floor
            if self._skip:
                cut = min(self._skip, len(pcm))
                pcm = pcm[cut:]
                self._skip -= cut
            self._append(pcm)
            self._mark(speech)
            start += dur

    # -- l16 ----------------------------------------------------------------------------

    def _l16(self, chunk: bytes) -> None:
        data = self._tail + chunk
        usable = len(data) - len(data) % (2 * _L16_BLOCK)
        self._tail = data[usable:]
        if not usable:
            return
        samples = np.frombuffer(data[:usable], dtype=">i2").astype(np.int16)
        for i in range(0, len(samples), _L16_BLOCK):
            block = samples[i : i + _L16_BLOCK]
            self._check(self._n)
            self._append(block)
            self._mark(_rms(block) >= self._s.rms_floor)

    # -- shared -------------------------------------------------------------------------

    def _append(self, pcm: np.ndarray) -> None:
        if self._n + len(pcm) > self._cap:
            raise AudioTooLong("audio exceeds the cap")
        if len(pcm):
            self._chunks.append(pcm)
            self._n += len(pcm)

    def _mark(self, speech: bool) -> None:
        if speech:
            self._epoch += 1
            self._speech_end = self._n
        else:
            self._check(self._n)

    def _check(self, pos: int) -> None:
        """Queue a snapshot when the gap since the last speech-bearing packet is long enough."""
        if (
            self._epoch > 0
            and self._epoch != self._spec_epoch
            and pos - self._speech_end >= self._gap
        ):
            self._ready.append(self._snapshot())

    def _snapshot(self) -> Snapshot:
        self._spec_epoch = self._epoch
        samples = np.concatenate(self._chunks) if self._chunks else np.zeros(0, np.int16)
        return Snapshot(samples, self.rate, self._epoch)

    def take_snapshots(self) -> list[Snapshot]:
        """Return and clear the snapshots the timeline rule has queued."""
        ready, self._ready = self._ready, []
        return ready

    def speculate_now(self) -> Snapshot | None:
        """Wall-clock path: snapshot now if speech occurred and has not been cached yet."""
        if self._epoch > 0 and self._epoch != self._spec_epoch:
            return self._snapshot()
        return None

    def full(self) -> Snapshot:
        """The whole buffer, as a snapshot at the current epoch."""
        samples = np.concatenate(self._chunks) if self._chunks else np.zeros(0, np.int16)
        return Snapshot(samples, self.rate, self._epoch)

    def cache_valid(self, snap: Snapshot) -> bool:
        """True while no speech-bearing packet has arrived after ``snap`` was taken."""
        return snap.epoch == self._epoch
