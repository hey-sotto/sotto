# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors

"""Pin-site helpers for the engine autobump (#53).

Today this holds the generated "published state" block in `eval/CLAUDE.md`. The block is
written only from `comparison.json`, so a pin bump rewrites it instead of a person editing prose.
"""

from __future__ import annotations

from typing import Any

BLOCK_START = "<!-- autobump:published-state -->"
BLOCK_END = "<!-- /autobump:published-state -->"


def _join(items: list[str]) -> str:
    """Join items as a plain English list (`a`, `a and b`, `a, b and c`)."""
    if len(items) <= 1:
        return "".join(items)
    return ", ".join(items[:-1]) + " and " + items[-1]


def render_published_state(comparison: dict[str, Any]) -> str:
    """Render the published-state block body from a parsed `comparison.json`.

    Arguments:
        comparison: The parsed comparison artifact (`pinned_engine`, `recommended`, `rows`).

    Returns:
        The text that sits between the block markers, including its leading and trailing
        newline.
    """
    pin = comparison["pinned_engine"]
    rows = comparison["rows"]
    on_pin = [f"`{r['model_tag']}`" for r in rows if r["engine_version"] == pin]
    off = [r for r in rows if r["engine_version"] != pin]
    engines = sorted({r["engine_version"] for r in off})
    text = (
        f"- Published state: {len(rows)} models. {len(on_pin)} ({_join(on_pin)}) are measured "
        f"on the pinned Ollama {pin}."
    )
    if off:
        text += (
            f" The other {len(off)} stay as historical measurements on {_join(engines)}, "
            'shown with an "off" engine stamp, and cannot be recommended until measured '
            "again on the pin."
        )
    text += f" The recommended model is `{comparison['recommended']}`."
    return f"\n{text}\n"


def replace_block(text: str, body: str) -> str:
    """Swap the text between the published-state markers for `body`.

    Arguments:
        text: The full file text.
        body: The new content between the markers.

    Returns:
        The file text with the block replaced.

    Raises:
        ValueError: If either marker is missing.
    """
    start = text.find(BLOCK_START)
    end = text.find(BLOCK_END)
    if start < 0 or end < 0 or end < start:
        raise ValueError("published-state markers not found")
    return text[: start + len(BLOCK_START)] + body + text[end:]
