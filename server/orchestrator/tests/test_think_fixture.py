# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors

"""Guard for the recorded native Ollama thinking stream.

The fixture is a real ``/api/chat`` NDJSON stream recorded with ``think: true`` by
``tests/test_gpu_thinking.py``. It pins the shape the thinking parser relies on: reasoning
arrives in ``message.thinking`` on lines apart from ``message.content``.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

FIXTURE = Path(__file__).parent / "fixtures" / "ollama_think_stream.ndjson"


def _lines() -> list[dict[str, Any]]:
    return [json.loads(raw) for raw in FIXTURE.read_text().splitlines() if raw.strip()]


def test_think_fixture_has_separate_thinking_and_content_lines() -> None:
    """Thinking and content never share a line; the stream ends with done true."""
    lines = _lines()
    messages = [line["message"] for line in lines if "message" in line]
    assert any(m.get("thinking") and not m.get("content") for m in messages)
    assert any(m.get("content") and not m.get("thinking") for m in messages)
    content = "".join(m.get("content", "") for m in messages)
    assert "<think>" not in content and "</think>" not in content
    assert lines[-1]["done"] is True
