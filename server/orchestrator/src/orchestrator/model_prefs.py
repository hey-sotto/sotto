# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Durable model preferences: the pinned active model (issue #226).

Picking a single active model must survive an orchestrator restart, so the
choice is persisted outside the process. This is a deliberately tiny JSON file
(``{"active": "<tag>" | null}``) rather than a new database table: it holds one
scalar preference, is read once per request to resolve the selected model, and never
needs a migration or a query. The path is configured (``SOTTO_MODEL_PREFS_FILE``);
a missing file simply means nothing has been picked.
"""

from __future__ import annotations

import json
import logging
import os
from pathlib import Path

from orchestrator.model.tags import canonical_tag

logger = logging.getLogger(__name__)

_ACTIVE_KEY = "active"


def resolve_selected_model(
    *, persisted: str | None, configured: str | None, recommended: str
) -> str:
    """Choose the model Sotto runs, from its three possible sources.

    Arguments:
        persisted: The model picked in an app, saved in the preferences file.
        configured: The model named by ``SOTTO_MODEL``.
        recommended: The recommended model from the packaged evaluation data.

    Returns:
        The first non-empty of persisted, configured and recommended, spelled the
        way Ollama lists it (a bare name gains ``:latest``), so the tag the apps
        are told is in use matches a row in the installed listing.
    """
    return canonical_tag(persisted or configured or recommended)


class ModelPrefs:
    """The persisted model preferences, backed by a small JSON file.

    The active model is cached in memory and mirrored to disk on every write, so a
    read is cheap on the hot request path and a restart re-reads the last choice.
    A malformed or unreadable file degrades to "no active model" (a logged
    warning) rather than failing the process: the preference is a convenience, not
    a correctness invariant.

    Arguments:
        path: The JSON file backing the preferences. Its parent directory is
            created on the first write; the file need not exist to read.
    """

    def __init__(self, path: Path) -> None:
        self._path = path
        self._active = self._read_active()

    def get_active(self) -> str | None:
        """Return the picked model tag, or None when nothing has been picked."""
        return self._active

    def set_active(self, model: str | None) -> None:
        """Persist the active model tag (or clear it) and update the cache.

        The file is written before the cache changes, so a failed write leaves both
        on the previous pick rather than serving a pick that a restart would forget.

        Arguments:
            model: The backend tag to pin as the single active model, or None to
                clear the pick.

        Raises:
            OSError: When the file cannot be written. The cached pick is unchanged.
        """
        active = model or None
        self._write(active)
        self._active = active

    def _read_active(self) -> str | None:
        """Load the active model from disk, tolerating an absent or bad file."""
        try:
            raw = self._path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return None
        except OSError:
            logger.warning("could not read model prefs at %s; assuming none", self._path)
            return None
        try:
            payload = json.loads(raw)
        except json.JSONDecodeError:
            logger.warning("model prefs at %s is not valid JSON; assuming none", self._path)
            return None
        active = payload.get(_ACTIVE_KEY) if isinstance(payload, dict) else None
        return active if isinstance(active, str) and active else None

    def _write(self, active: str | None) -> None:
        """Write the active model to disk atomically.

        Writes a sibling temp file and ``os.replace``s it into place, so a crash
        mid-write can never leave a half-written prefs file that would read back as
        corrupt on the next start.

        Arguments:
            active: The tag to persist, or None for no pick.
        """
        self._path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self._path.with_name(f"{self._path.name}.tmp")
        tmp.write_text(json.dumps({_ACTIVE_KEY: active}), encoding="utf-8")
        os.replace(tmp, self._path)
