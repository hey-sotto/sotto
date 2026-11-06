# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""The project notes block as the renderer writes it, for tests that compare one."""

from __future__ import annotations

import json

from orchestrator.project_notes import NOTES_FRAMING


def notes_block(*notes: str) -> str:
    """Build the block ``render_notes_block`` renders for ``notes``, in order.

    Arguments:
        notes: The live notes' texts, oldest first.

    Returns:
        The heading, the framing line, and one quoted line per note.
    """
    lines = (f"- {json.dumps(note, ensure_ascii=False)}" for note in notes)
    return "\n".join(["## Project notes", NOTES_FRAMING, *lines])
