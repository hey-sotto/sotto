# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors

from __future__ import annotations

import threading
import time
from collections.abc import AsyncIterator, Iterable

import httpx
import numpy as np
import pytest

from recognizer.app import create_app
from recognizer.config import Settings

from .oggtools import OggBuilder, opus_packets

HEAD, SPEECH = opus_packets("speech.opus")
_, SILENCE = opus_packets("silence.opus")
MS = 48


class FakeEngine:
    """Records decode calls; never loads a model."""

    def __init__(self, text: str = "set a timer for ten minutes", loaded: bool = True) -> None:
        self.loaded = loaded
        self.text = text
        self.calls: list[tuple[int, int]] = []  # (n_samples, rate)
        self.gate: threading.Event | None = None
        self.entered = threading.Event()
        self.delay = 0.0

    def transcribe(self, samples: np.ndarray, rate: int) -> str:
        self.calls.append((len(samples), rate))
        self.entered.set()
        if self.gate is not None:
            self.gate.wait(5)
        if self.delay:
            time.sleep(self.delay)
        return self.text


@pytest.fixture
def engine() -> FakeEngine:
    return FakeEngine()


@pytest.fixture
def settings() -> Settings:
    return Settings()


@pytest.fixture
def app(engine, settings):
    return create_app(settings, engine)


@pytest.fixture
async def client(app) -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://recognizer") as c:
        yield c


def ogg_utterance(n_packets: int = 40, tail_gap_ms: int = 0) -> bytes:
    b = OggBuilder(HEAD)
    for i in range(0, n_packets, 5):
        b.page(SPEECH[i : i + 5])
    if tail_gap_ms:
        b.page(SILENCE[:1], gap_samples=tail_gap_ms * MS)
    return b.bytes()


async def chunks(data: bytes, size: int = 700, pause: float = 0.0) -> AsyncIterator[bytes]:
    import asyncio

    for i in range(0, len(data), size):
        yield data[i : i + size]
        if pause:
            await asyncio.sleep(pause)


async def timed(parts: Iterable[tuple[bytes, float]]) -> AsyncIterator[bytes]:
    """Yield (chunk, sleep_after) pairs."""
    import asyncio

    for data, wait in parts:
        yield data
        if wait:
            await asyncio.sleep(wait)


OGG = {"content-type": "audio/ogg; codecs=opus"}
URL = "/v1/audio/transcriptions"
