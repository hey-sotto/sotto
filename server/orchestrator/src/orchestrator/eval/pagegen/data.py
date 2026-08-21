# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors
"""Committed-data loaders for the model-evaluations page generator."""

import dataclasses
import json
from pathlib import Path


@dataclasses.dataclass(frozen=True, slots=True)
class ComparisonRow:
    """One model's row in the cross-model comparison table.

    Arguments:
        model_tag: The model's Ollama tag or registry reference.
        family: The model family name (for example ``"Gemma"``).
        engine_version: The Ollama build the row was measured on.
        safety: Safety score as a percentage.
        tool: Tool-selection score as a percentage.
        ttft_ms: Time to first token, in milliseconds.
        multimodal: Whether the model accepts image input.
        verdict: A short label such as ``"quality"`` or ``"alt"``.
        disqualified: The disqualification reason, or ``None`` if not disqualified.
        recommended_tier: The shipped tier this model is recommended for
            (``"fast"``, ``"quality"``, or ``"edge"``), or ``None``.
    """

    model_tag: str
    family: str
    engine_version: str
    safety: float
    tool: float
    ttft_ms: float
    multimodal: bool
    verdict: str
    disqualified: str | None
    recommended_tier: str | None


def load_comparison(path: Path) -> list[ComparisonRow]:
    """Load the committed cross-model comparison artifact.

    Arguments:
        path: Path to ``comparison.json``.

    Returns:
        One ``ComparisonRow`` per model, in file order.
    """
    data = json.loads(path.read_text())
    return [ComparisonRow(**row) for row in data["rows"]]
