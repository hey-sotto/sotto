# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""How a chat started by the wake word comes to be listed (api.md 7.8).

A chat the phone's wake overlay starts (a turn sent with ``X-Sotto-Origin: wake``)
is hidden from the chat list, since most such chats are one-off commands. It is
promoted into the list for good when the owner comes back to it from the app (any
turn without that header), or when it becomes a real back-and-forth: its
:data:`PROMOTE_AFTER_USER_TURNS`-th recorded user turn. The store applies both
rules in :meth:`~orchestrator.store.ChatStore.record_turn`.
"""

from __future__ import annotations

from typing import Final, Literal

PROMOTE_AFTER_USER_TURNS: Final = 3
"""The user turn count at which a hidden wake chat is promoted anyway."""

WAKE_ORIGIN: Final[Literal["wake"]] = "wake"
"""The only value ``X-Sotto-Origin`` takes: a turn from the phone's wake overlay."""
