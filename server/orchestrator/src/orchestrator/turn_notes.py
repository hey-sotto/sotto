# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Remember the note each stored user message was first sent with.

Every user message the model sees ends with a bracketed note from Sotto (the time
and how the reply will be delivered, docs/specs/agent-loop.md section 7.1). For the
model runner's prompt cache to carry a conversation from one turn to the next, an
earlier user message must render to the same bytes on every later turn, so it must
keep the note it was first sent with. History arrives from the client without
those notes, so the assembler remembers them here, in process: a bounded,
least-recently-used memo keyed on the chat, the message's position, and a hash of
its content.

A miss (after a restart, or a client that edits its history) only costs one cold
turn, since the runner's cache does not survive a restart either.
"""

from __future__ import annotations

import hashlib
import threading
from collections import OrderedDict

type TurnNoteKey = tuple[str, int, str]

# A few thousand notes is many conversations' worth, at well under a megabyte.
DEFAULT_CAPACITY = 4096


def turn_note_key(chat_id: str, position: int, content: str) -> TurnNoteKey:
    """Build the memo key for one user message.

    Arguments:
        chat_id: The server-resolved chat the message belongs to.
        position: The message's index in the turn's history.
        content: The message's content as the client sent it.

    Returns:
        The key: the chat id, the position, and a SHA-256 of the content.
    """
    return (chat_id, position, hashlib.sha256(content.encode("utf-8")).hexdigest())


class TurnNoteMemo:
    """A bounded, thread-safe LRU map from a user message to its rendered note.

    Arguments:
        capacity: The most notes kept; inserting past it evicts the least recently
            used.

    Raises:
        ValueError: If ``capacity`` is below one.
    """

    def __init__(self, capacity: int = DEFAULT_CAPACITY) -> None:
        if capacity < 1:
            raise ValueError("a turn-note memo needs room for at least one note")
        self._capacity = capacity
        self._notes: OrderedDict[TurnNoteKey, str] = OrderedDict()
        self._lock = threading.Lock()

    def get(self, key: TurnNoteKey) -> str | None:
        """Return the note remembered for ``key``, marking it recently used.

        Arguments:
            key: The message's key from :func:`turn_note_key`.

        Returns:
            The note, or None when the memo does not hold one.
        """
        with self._lock:
            note = self._notes.get(key)
            if note is not None:
                self._notes.move_to_end(key)
            return note

    def put(self, key: TurnNoteKey, note: str) -> None:
        """Remember ``note`` for ``key``, evicting the least recently used past the cap.

        Arguments:
            key: The message's key from :func:`turn_note_key`.
            note: The rendered note the message was sent with.
        """
        with self._lock:
            self._notes[key] = note
            self._notes.move_to_end(key)
            while len(self._notes) > self._capacity:
                self._notes.popitem(last=False)

    def clear(self) -> None:
        """Forget every note."""
        with self._lock:
            self._notes.clear()

    def __len__(self) -> int:
        """Return how many notes the memo holds."""
        with self._lock:
            return len(self._notes)
