# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors

"""Live check that the pinned Ollama streams reasoning in ``message.thinking``.

Marked ``gpu``: it needs a real Ollama (the engine pinned in the packaged comparison) and
reuses the chat model that engine already holds. Set ``SOTTO_RECORD_THINK_FIXTURE`` to a path
to write the raw NDJSON lines of the ``think: true`` stream, with the ``model`` field
replaced by ``test-model:1b``.
"""

from __future__ import annotations

import functools
import json
import os
from pathlib import Path
from typing import Any

import httpx
import pytest

from orchestrator.eval.packaged import load_comparison, recommended_tag
from orchestrator.model.testing import live_test_model

pytestmark = pytest.mark.gpu

COMPARISON = Path(__file__).parents[1] / "eval" / "comparison" / "v1" / "comparison.json"
OLLAMA_HOST = os.environ.get("OLLAMA_HOST", "http://127.0.0.1:11434")


@functools.cache
def _model_tag() -> str:
    """The model the live checks run on, read from the engine once per session."""
    resident: list[dict[str, Any]] = []
    installed: list[dict[str, Any]] = []
    try:
        resident = httpx.get(f"{OLLAMA_HOST}/api/ps", timeout=10).json().get("models") or []
        installed = httpx.get(f"{OLLAMA_HOST}/api/tags", timeout=10).json().get("models") or []
    except (httpx.HTTPError, ValueError):
        pass
    return live_test_model(
        os.environ.get("SOTTO_MODEL", ""), resident, installed, recommended_tag(load_comparison())
    )


def _stream_chat(*, think: bool, prompt: str) -> list[dict[str, Any]]:
    """Stream one native ``/api/chat`` turn and return its decoded NDJSON lines."""
    body = {
        "model": _model_tag(),
        "messages": [{"role": "user", "content": prompt}],
        "stream": True,
        "think": think,
        "options": {"temperature": 0.0},
    }
    raws: list[str] = []
    with httpx.stream("POST", f"{OLLAMA_HOST}/api/chat", json=body, timeout=300) as response:
        response.raise_for_status()
        raws = [line for line in response.iter_lines() if line.strip()]
    lines = [json.loads(raw) for raw in raws]
    target = os.environ.get("SOTTO_RECORD_THINK_FIXTURE")
    if think and target:
        scrubbed = [json.dumps({**line, "model": "test-model:1b"}) for line in lines]
        Path(target).write_text("\n".join(scrubbed) + "\n")
    return lines


def test_engine_is_the_pinned_version() -> None:
    """The native thinking field is only verified against the pinned engine."""
    version = httpx.get(f"{OLLAMA_HOST}/api/version", timeout=10).json()["version"]
    pinned = json.loads(COMPARISON.read_text())["pinned_engine"]
    assert version == pinned


def test_think_true_streams_reasoning_in_message_thinking() -> None:
    lines = _stream_chat(think=True, prompt="What is 17 * 24? Answer with the number.")
    thinking = "".join(
        m.get("thinking", "") for m in (x["message"] for x in lines if "message" in x)
    )
    content = "".join(m.get("content", "") for m in (x["message"] for x in lines if "message" in x))
    assert thinking.strip() != ""
    assert "408" in content
    assert "<think>" not in content and "</think>" not in content
    assert lines[-1]["done"] is True


def test_think_false_streams_no_thinking_field() -> None:
    lines = _stream_chat(think=False, prompt="Say hi.")
    assert all(not x["message"].get("thinking") for x in lines if "message" in x)
    content = "".join(m.get("content", "") for m in (x["message"] for x in lines if "message" in x))
    assert content.strip() != ""
