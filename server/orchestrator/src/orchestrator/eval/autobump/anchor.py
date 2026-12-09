# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors

"""The human-reviewed baseline (anchor) and the memory reference (#53)."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ..types import EvalReport
from .counts import Counts, report_counts


@dataclass(frozen=True)
class ModelAnchor:
    """One model's anchored counts.

    Arguments:
        total: Pooled draws and passes.
        dimensions: Draws and passes per scored dimension with `n > 0`.
    """

    total: Counts
    dimensions: dict[str, Counts]


@dataclass(frozen=True)
class Anchor:
    """The anchor file, read.

    Arguments:
        engine: The Ollama version the anchored baselines were measured on.
        reviewed_in: The issue or PR where a human reviewed the anchor.
        models: Anchored counts per model tag.
    """

    engine: str
    reviewed_in: str
    models: dict[str, ModelAnchor]

    def total_counts(self, model: str) -> Counts | None:
        """Return a model's pooled counts, or None when it is not in the anchor."""
        entry = self.models.get(model)
        return entry.total if entry is not None else None

    def dimension_counts(self, model: str) -> dict[str, Counts] | None:
        """Return a model's per-dimension counts, or None when it is not in the anchor."""
        entry = self.models.get(model)
        return dict(entry.dimensions) if entry is not None else None


def build_anchor(reports: dict[str, EvalReport], *, engine: str, reviewed_in: str) -> dict:
    """Build the anchor JSON from baselines, using the same counts the guards use.

    Arguments:
        reports: Reports keyed by model tag.
        engine: The Ollama version the reports were measured on.
        reviewed_in: The issue or PR of the human review.

    Returns:
        A JSON-ready dict: pooled draws and passes per model plus every scored
        dimension with `n > 0`, models in sorted order.
    """
    models: dict[str, Any] = {}
    for tag in sorted(reports):
        total, dims = report_counts(reports[tag])
        models[tag] = {
            "draws": total.draws,
            "passes": total.passes,
            "dimensions": {
                name: {"draws": c.draws, "passes": c.passes} for name, c in sorted(dims.items())
            },
        }
    return {"engine": engine, "reviewed_in": reviewed_in, "models": models}


def _counts(path: Path, where: str, raw: Any) -> Counts:
    if not isinstance(raw, dict):
        raise ValueError(f"{path}: {where} must be an object")
    draws, passes = raw.get("draws"), raw.get("passes")
    for value in (draws, passes):
        if not isinstance(value, int) or isinstance(value, bool) or value < 0:
            raise ValueError(f"{path}: {where} needs non-negative integer draws and passes")
    if passes > draws:
        raise ValueError(f"{path}: {where} has more passes than draws")
    return Counts(draws, passes)


def load_anchor(path: Path) -> Anchor:
    """Read and validate `anchor.json`.

    Arguments:
        path: Path to the anchor file.

    Returns:
        The parsed `Anchor`.

    Raises:
        ValueError: If a field is missing or has the wrong type.
    """
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"{path}: anchor must be a JSON object")
    for key in ("engine", "reviewed_in"):
        if not isinstance(data.get(key), str):
            raise ValueError(f"{path}: {key} must be a string")
    raw_models = data.get("models")
    if not isinstance(raw_models, dict):
        raise ValueError(f"{path}: models must be an object")
    models: dict[str, ModelAnchor] = {}
    for tag, raw in raw_models.items():
        total = _counts(path, f"model {tag!r}", raw)
        raw_dims = raw.get("dimensions")
        if not isinstance(raw_dims, dict):
            raise ValueError(f"{path}: model {tag!r} dimensions must be an object")
        dims = {
            name: _counts(path, f"model {tag!r} dimension {name!r}", c)
            for name, c in raw_dims.items()
        }
        models[tag] = ModelAnchor(total, dims)
    return Anchor(data["engine"], data["reviewed_in"], models)


def load_memory(path: Path) -> dict[str, int]:
    """Read `memory.json`, the reference peak footprint per model.

    Arguments:
        path: Path to the memory file.

    Returns:
        Model tag to reference peak bytes.

    Raises:
        ValueError: If the file is malformed.
    """
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or not isinstance(data.get("engine"), str):
        raise ValueError(f"{path}: memory needs a string engine")
    models = data.get("models")
    if not isinstance(models, dict):
        raise ValueError(f"{path}: models must be an object")
    for tag, value in models.items():
        if not isinstance(value, int) or isinstance(value, bool) or value < 0:
            raise ValueError(f"{path}: {tag!r} must be a non-negative integer of bytes")
    return dict(models)
