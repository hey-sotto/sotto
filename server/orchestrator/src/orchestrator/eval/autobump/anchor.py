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


class AnchorError(ValueError):
    """An anchor or memory file that is missing, malformed or empty."""


@dataclass(frozen=True)
class MemoryFile:
    """The memory reference file, read.

    Arguments:
        engine: The Ollama version the reference footprints were measured on.
        models: Model tag to reference peak bytes.
    """

    engine: str
    models: dict[str, int]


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
        """Return a model's pooled counts.

        Arguments:
            model: The model tag.

        Returns:
            The pooled counts, or None when the model is not in the anchor.
        """
        entry = self.models.get(model)
        return entry.total if entry is not None else None

    def dimension_counts(self, model: str) -> dict[str, Counts] | None:
        """Return a model's per-dimension counts.

        Arguments:
            model: The model tag.

        Returns:
            A copy of the counts per dimension (each with `n > 0`), or None when the
            model is not in the anchor.
        """
        entry = self.models.get(model)
        return dict(entry.dimensions) if entry is not None else None


def build_anchor(
    reports: dict[str, EvalReport], *, engine: str, reviewed_in: str
) -> dict[str, Any]:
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


def _read_object(path: Path, what: str) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise AnchorError(f"{path}: invalid JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise AnchorError(f"{path}: {what} must be a JSON object")
    return data


def _is_count(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def _counts(path: Path, where: str, raw: Any) -> Counts:
    if not isinstance(raw, dict):
        raise AnchorError(f"{path}: {where} must be an object")
    draws, passes = raw.get("draws"), raw.get("passes")
    if not _is_count(draws) or not _is_count(passes):
        raise AnchorError(f"{path}: {where} needs non-negative integer draws and passes")
    if draws == 0:
        raise AnchorError(f"{path}: {where} has zero draws; the anchor holds only n > 0")
    if passes > draws:
        raise AnchorError(f"{path}: {where} has more passes than draws")
    return Counts(draws, passes)


def load_anchor(path: Path) -> Anchor:
    """Read and validate `anchor.json`.

    Arguments:
        path: Path to the anchor file.

    Returns:
        The parsed `Anchor`.

    Raises:
        AnchorError: If the JSON is invalid, a field is missing or mistyped, `models` or
            a model's `dimensions` is empty, a count is negative or zero where it must be
            positive, or passes exceed draws. The message names the file.
    """
    data = _read_object(path, "anchor")
    for key in ("engine", "reviewed_in"):
        if not isinstance(data.get(key), str):
            raise AnchorError(f"{path}: {key} must be a string")
    raw_models = data.get("models")
    if not isinstance(raw_models, dict):
        raise AnchorError(f"{path}: models must be an object")
    if not raw_models:
        raise AnchorError(f"{path}: models is empty; an empty anchor would pass every guard")
    models: dict[str, ModelAnchor] = {}
    for tag, raw in raw_models.items():
        total = _counts(path, f"model {tag!r}", raw)
        raw_dims = raw.get("dimensions")
        if not isinstance(raw_dims, dict):
            raise AnchorError(f"{path}: model {tag!r} dimensions must be an object")
        if not raw_dims:
            raise AnchorError(f"{path}: model {tag!r} has no dimensions")
        dims = {
            name: _counts(path, f"model {tag!r} dimension {name!r}", c)
            for name, c in raw_dims.items()
        }
        models[tag] = ModelAnchor(total, dims)
    return Anchor(data["engine"], data["reviewed_in"], models)


def load_memory_file(path: Path) -> MemoryFile:
    """Read `memory.json`, the reference peak footprint per model.

    Arguments:
        path: Path to the memory file.

    Returns:
        The engine the references were measured on and the bytes per model.

    Raises:
        AnchorError: If the JSON is invalid or the shape is wrong. The message names the file.
    """
    data = _read_object(path, "memory")
    engine = data.get("engine")
    if not isinstance(engine, str):
        raise AnchorError(f"{path}: engine must be a string")
    models = data.get("models")
    if not isinstance(models, dict):
        raise AnchorError(f"{path}: models must be an object")
    for tag, value in models.items():
        if not _is_count(value):
            raise AnchorError(f"{path}: {tag!r} must be a non-negative integer of bytes")
    return MemoryFile(engine, dict(models))


def load_memory(path: Path) -> dict[str, int]:
    """Read the reference peak bytes per model from `memory.json`.

    Arguments:
        path: Path to the memory file.

    Returns:
        Model tag to reference peak bytes. The engine is dropped; use `load_memory_file`
        when a caller must check it against the pin.

    Raises:
        AnchorError: If the file is invalid (see `load_memory_file`).
    """
    return load_memory_file(path).models
