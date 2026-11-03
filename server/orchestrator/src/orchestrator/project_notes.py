# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Project notes: the block a project's chats carry, and the meter that sizes it.

A shared chat contributes short notes to its project (the store keeps them in
``project_notes``). Every chat in the project gets them as one block in its
system message, rendered here. The block is capped at about
:data:`NOTES_TOKEN_CAP` tokens, and the project screen shows how much of that the
current notes use, estimated by :func:`estimate_tokens` over the rendered block.
"""

from __future__ import annotations

from orchestrator.store import ProjectNote

NOTES_TOKEN_CAP = 600
"""The most tokens the rendered notes block is meant to hold."""

_NOTES_HEADING = "## Project notes"

# A rough characters-per-token ratio for English text, used only for the meter
# and the cap, never for anything a model sees.
_CHARS_PER_TOKEN = 4


def estimate_tokens(text: str) -> int:
    """Estimate how many tokens a text costs: its characters over four, rounded up.

    Arguments:
        text: The text to size.

    Returns:
        The estimated token count; 0 for an empty text.
    """
    return -(-len(text) // _CHARS_PER_TOKEN)


def render_notes_block(notes: list[ProjectNote]) -> str | None:
    """Render a project's live notes as the block its chats carry.

    The block is a ``## Project notes`` heading followed by one ``- {content}``
    line per live note, oldest first. Tombstones are left out.

    Arguments:
        notes: The project's notes, in any order, tombstones allowed.

    Returns:
        The rendered block, or None when there is no live note.
    """
    live = sorted((n for n in notes if not n.deleted), key=lambda n: (n.created_at, n.id))
    if not live:
        return None
    return "\n".join([_NOTES_HEADING, *(f"- {note.content}" for note in live)])
