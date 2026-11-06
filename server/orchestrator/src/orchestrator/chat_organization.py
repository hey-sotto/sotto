# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""How chats are organized: wake-word chats and project notes sessions.

**Wake-word chats (api.md 7.8).** A chat the phone's wake overlay starts (a turn
sent with ``X-Sotto-Origin: wake``) is hidden from the chat list, since most such
chats are one-off commands. It is promoted into the list for good when the owner
comes back to it from the app (any turn without that header), or when it becomes a
real back-and-forth: its :data:`PROMOTE_AFTER_USER_TURNS`-th recorded user turn. The
store applies both rules in :meth:`~orchestrator.store.ChatStore.record_turn`.

**Notes sessions (agent-loop.md 7).** A chat in a project carries the project's notes
block in its system message. It keeps the block its session started with, so a note
written mid-session never changes the system message (the prompt cache). A session
ends after :data:`NOTES_SESSION_GAP_S` with no turn in the chat, and the next turn
starts a new one with the current notes (:func:`needs_notes_session`).
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Final, Literal

if TYPE_CHECKING:
    # Needed only for the annotation, so this module stays free of the store.
    from orchestrator.store import Chat

PROMOTE_AFTER_USER_TURNS: Final = 3
"""The user turn count at which a hidden wake chat is promoted anyway."""

WAKE_ORIGIN: Final[Literal["wake"]] = "wake"
"""The only value ``X-Sotto-Origin`` takes: a turn from the phone's wake overlay."""

NOTES_SESSION_GAP_S: Final = 1800
"""Seconds with no turn in a chat after which its notes session ends."""


def needs_notes_session(chat: Chat, now: float) -> bool:
    """Whether a turn on ``chat`` at ``now`` starts a new notes session.

    A chat with no session yet (a new chat, or one whose frozen block the store
    cleared because a note was edited or deleted, or the chat moved) starts one, and
    so does a chat whose last turn is more than :data:`NOTES_SESSION_GAP_S` ago.
    ``chat`` must be read before the turn is recorded on it, since recording moves
    its last activity to now.

    Arguments:
        chat: The chat as it was before this turn was recorded.
        now: The turn's wall-clock time, as a Unix timestamp.

    Returns:
        True when the turn should freeze the current notes, False to keep the
        chat's frozen block.
    """
    if chat.notes_session_at is None:
        return True
    return now - chat.last_activity_at > NOTES_SESSION_GAP_S
