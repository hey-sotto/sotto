# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors

"""Real Parakeet smoke test. Skipped unless SOTTO_RECOGNIZER_TEST_MODEL_DIR is set."""

import os
import resource
import time
from pathlib import Path

import httpx
import pytest

from recognizer.app import create_app
from recognizer.config import Settings
from recognizer.engine import SherpaEngine

from .conftest import OGG, URL, chunks, ogg_utterance

MODEL_DIR = os.environ.get("SOTTO_RECOGNIZER_TEST_MODEL_DIR")

pytestmark = [
    pytest.mark.model,
    pytest.mark.skipif(not MODEL_DIR, reason="SOTTO_RECOGNIZER_TEST_MODEL_DIR is not set"),
]


async def test_real_model_transcribes_the_fixture():
    engine = SherpaEngine(Path(MODEL_DIR), threads=4)
    t0 = time.perf_counter()
    engine.load()
    load_s = time.perf_counter() - t0
    app = create_app(Settings(model_dir=Path(MODEL_DIR)), engine)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://r") as c:
        # the first request warms the model; the second is the timing that matters
        for _ in range(2):
            r = await c.post(
                URL + "?response_format=verbose_json",
                content=chunks(ogg_utterance(80)),
                headers=OGG,
            )
        body = r.json()
    rss_mb = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / (1024 * 1024)  # bytes on macOS
    print(
        f"load={load_s:.2f}s decode_ms={body['x_sotto']['decode_ms']} "
        f"audio={body['duration']}s rss_mb={rss_mb:.0f} text_len={len(body['text'])}"
    )
    assert "timer" in body["text"].lower()
