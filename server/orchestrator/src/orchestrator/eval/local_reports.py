# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""The store of evaluation reports run on this Mac (#418).

One file per model under a directory next to the model preferences. Only a
complete run is kept, so a quick partial run cannot replace the full report a
model's verdict was computed from.
"""

from __future__ import annotations

import logging
import os
import tempfile
from pathlib import Path

from ..model.tags import canonical_tag
from .baseline import from_json, sanitize_tag, to_json
from .packaged import is_complete
from .types import EvalReport

logger = logging.getLogger(__name__)


def _path_for(tag: str, directory: Path) -> Path:
    # One model, one file: `foo` and `foo:latest` are the same model to Ollama.
    return directory / f"{sanitize_tag(canonical_tag(tag))}.json"


def save_local_report(report: EvalReport, directory: Path) -> Path | None:
    """Save a complete report, replacing the model's previous one.

    The write is atomic (a temp file in the same directory, then ``os.replace``),
    so a crash never leaves a half-written report.

    Arguments:
        report: The finished report.
        directory: The store directory, created when missing.

    Returns:
        The file written, or None when the report is incomplete or the write
        failed.
    """
    if not is_complete(report):
        return None
    target = _path_for(report.model_tag, directory)
    tmp_name: str | None = None
    try:
        directory.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(
            "w", dir=directory, prefix=".report-", suffix=".tmp", delete=False
        ) as tmp:
            tmp_name = tmp.name
            tmp.write(to_json(report))
            tmp.flush()
            os.fsync(tmp.fileno())
        os.replace(tmp_name, target)
    except (OSError, ValueError) as exc:
        logger.warning("could not save the evaluation report for %s: %s", report.model_tag, exc)
        if tmp_name is not None:
            Path(tmp_name).unlink(missing_ok=True)
        return None
    return target


def load_local_report(tag: str, directory: Path) -> EvalReport | None:
    """Read a model's saved report.

    Arguments:
        tag: The model tag.
        directory: The store directory.

    Returns:
        The report, or None when there is none, the file cannot be read, or it holds
        another model's report (two tags can share a file name once ':' and '/' are
        both written as '_').
    """
    path = _path_for(tag, directory)
    try:
        report = from_json(path.read_text())
    except FileNotFoundError:
        return None
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        logger.warning("ignoring the unreadable evaluation report %s: %s", path, exc)
        return None
    if not isinstance(report.model_tag, str) or canonical_tag(report.model_tag) != canonical_tag(
        tag
    ):
        return None
    return report
