# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors

"""Chat and project store interface.

This module defines the abstract persistence contract for projects, chats, and
messages from ``docs/specs/data-and-rest.md`` section 5, plus the in-memory
implementation used for local development and fast tests. The SQL-backed
implementation lives in :mod:`orchestrator.sql_store`; both satisfy the same
:class:`ChatStore` interface so the HTTP layer never depends on a backend.

The shared pieces every backend reuses live here too: the :class:`Page`
envelope, the opaque cursor codec (so a cursor minted by one backend decodes in
any other), and the :data:`UNSET` sentinel that lets ``list_chats`` tell "no
project filter" apart from "only project-less chats".
"""

from __future__ import annotations

import base64
import copy
import dataclasses
import json
import threading
import time
import uuid
from abc import ABC, abstractmethod
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal, get_args

from orchestrator import key_rotation
from orchestrator.activity import local_served_item
from orchestrator.memory_policy import MemoryOverrides
from orchestrator.project_notes import one_line, render_notes_block

# Type aliases for the identifiers used throughout the store.
type ProjectId = str
type ChatId = str

LOCAL_TURN_REPLY_OFFSET_S = 0.001
"""A phone-reported reply is stored this long after the user message it answers."""

# Where a chat started: typed or in-app voice (``app``), or the wake-word overlay
# (``wake``).
type ChatOrigin = Literal["app", "wake"]
CHAT_ORIGINS: frozenset[str] = frozenset(get_args(ChatOrigin.__value__))

# The scope a tool policy applies at, narrowest last (tools.md section 4.2).
type ToolScope = Literal["global", "project", "chat"]
# The per-scope confirmation override (tools.md section 4.2, the ``confirm``
# column): force or suppress a per-use consent prompt, or null to inherit the
# tier default (section 5).
type ConfirmPolicy = Literal["always", "never"]

# Scope precedence for enablement resolution: a chat override beats its project,
# which beats the account-wide global default (tools.md section 4.2).
_SCOPE_RANK: dict[str, int] = {"global": 1, "project": 2, "chat": 3}
_CONFIRM_VALUES: frozenset[str] = frozenset({"always", "never"})


class NotesWriteRefused(ValueError):
    """A note extraction's write was refused because the chat changed under it.

    Raised by :meth:`ChatStore.replace_chat_notes` when the chat is no longer
    shared, or no longer in the project the extraction read it in. Nothing is
    written. A subclass of ``ValueError`` so a caller mapping value errors to a
    client error covers it.
    """


class ChatNotInProject(ValueError):
    """A chat was to be shared while it is not in a project other than the default.

    Raised by :meth:`ChatStore.update_chat` from inside its locked transaction, so
    a move into the default project that commits first is always seen. Nothing is
    written. A subclass of ``ValueError`` so a caller mapping value errors to a
    client error covers it.
    """


class InvalidChatOrigin(ValueError):
    """A chat was created with an origin other than ``app`` or ``wake``.

    Raised by :meth:`ChatStore.create_chat`. A subclass of ``ValueError`` so a
    caller mapping value errors to a client error covers it.
    """


class StoreBusy(RuntimeError):
    """The store gave up taking its locks because the rows kept changing under it.

    Raised by the SQL store when a chat moved to another project on every attempt
    to lock it. Nothing was written, and the same call is expected to succeed when
    retried a moment later.
    """


@dataclass(slots=True)
class Message:
    """A single chat message.

    Arguments:
        role: The author role, one of "system", "user", "assistant", or "tool".
        content: The textual content of the message. May be empty, never null.
        id: Unique message identifier, assigned by the store on append.
        chat_id: Identifier of the owning chat, set by the store on append.
        created_at: Unix timestamp (seconds) when the message was recorded.
        turn_id: The client's id for the turn a user message started
            (``X-Sotto-Turn-Id``), or None. Unique per chat when set. It is a
            retry key, never part of the REST message object.
        finish_reason: Why an assistant reply ended (``stop`` or ``length``), or
            None. Kept so a retried turn replays the same reason; never part of the
            REST message object.
        activity: The turn's settled activity items as wire-shaped dicts
            (``activity.item_to_wire``), or None for a user message and for a
            reply stored without any. Served as ``activity`` on the REST message.
    """

    role: str
    content: str
    id: str = ""
    chat_id: ChatId = ""
    created_at: float = field(default_factory=time.time)
    turn_id: str | None = None
    finish_reason: str | None = None
    activity: list[dict[str, object]] | None = None


@dataclass(slots=True)
class TurnReply:
    """The assistant reply stored for a keyed turn (api.md 7.7).

    Arguments:
        text: The reply text.
        finish_reason: Why it ended, or None for a reply stored without one.
        activity: The turn's settled activity items as wire-shaped dicts, or None
            for a reply stored without any.
    """

    text: str
    finish_reason: str | None = None
    activity: list[dict[str, object]] | None = None


@dataclass(slots=True, frozen=True)
class PeerCaps:
    """The last ``caps.report`` a phone sent: capability keys and the Shizuku flag only.

    Kept so the first prompt after an orchestrator restart renders the same tool block the
    phone's first turn will (see ``SidecarControlChannel.restore_caps``). It carries no contact,
    device or account identifier, and is sealed at rest like the rest of the store.

    Arguments:
        granted: Capability keys the phone has granted.
        requestable: Capability keys it can ask for at the point of use.
        shizuku: Whether the Shizuku bridge was available.
    """

    granted: list[str]
    requestable: list[str]
    shizuku: bool


@dataclass(slots=True)
class TurnToolCall:
    """The recorded outcome of one tool call a turn ran (idempotent retry, #445).

    Kept under ``(chat, turn id, call index)`` so a retried turn reuses the result
    instead of dispatching the tool again. Everything here is sealed at rest.

    Arguments:
        tool_name: The tool the model called.
        arguments: The arguments it passed; a rerun reuses the result only when
            the call at that index has the same name and arguments.
        status: The terminal status (``ok`` or ``denied``; no other is recorded).
        output: The tool output on ``ok``, or None.
        error: ``{"code": ..., "message": ...}`` on a non-ok status, or None.
        decision: The confirmation decision (``approved`` or ``denied``), or None.
    """

    tool_name: str
    arguments: dict[str, object]
    status: str
    output: dict[str, object] | None = None
    error: dict[str, str] | None = None
    decision: str | None = None


@dataclass(slots=True)
class Chat:
    """A chat thread, optionally owned by a project.

    The ``messages`` list is a convenience for the in-memory backend and is not
    part of the REST chat object, so it is excluded from equality: a chat read
    back from any backend compares equal to the one returned at creation
    regardless of how many messages were later appended.

    Arguments:
        id: Unique chat identifier.
        project_id: Identifier of the owning project, or None for a loose chat.
        title: Human-readable chat title, or None.
        created_at: Unix timestamp (seconds) when the chat was created.
        origin: Where the chat started: ``app`` or ``wake`` (the "Hey sotto"
            overlay).
        hidden: Whether the chat is kept out of the chat list (a wake chat that
            has not become a conversation yet).
        pinned: Whether the owner pinned the chat.
        shared: Whether the chat feeds its project's notes. Off by default.
        last_activity_at: Unix timestamp of the newest recorded turn, the chat
            list's sort key. Defaults to ``created_at``.
        user_turns: How many user turns the chat has recorded.
        notes_block: The project notes block this chat's session started with,
            or None. Sealed at rest under store encryption. Only
            :meth:`ChatStore.get_chat` reads it; every other chat a store returns
            (a listing, a write's result) carries None here, so a listing never
            opens up to a page of sealed blocks it does not show.
        notes_session_at: When the current notes session started, or None before
            the first one.
        notes_watermark: The ``created_at`` of the newest message note extraction
            has read, or None when nothing has been read.
        messages: Ordered messages, used only by the in-memory backend.
    """

    id: ChatId
    project_id: ProjectId | None = None
    title: str | None = None
    created_at: float = field(default_factory=time.time)
    origin: ChatOrigin = "app"
    hidden: bool = False
    pinned: bool = False
    shared: bool = False
    # None only until __post_init__ fills it with created_at.
    last_activity_at: float = None  # type: ignore[assignment]
    user_turns: int = 0
    notes_block: str | None = None
    notes_session_at: float | None = None
    notes_watermark: float | None = None
    messages: list[Message] = field(default_factory=list, compare=False)

    def __post_init__(self) -> None:
        """Default the last activity time to the creation time."""
        if self.last_activity_at is None:
            self.last_activity_at = self.created_at


@dataclass(slots=True)
class ProjectNote:
    """One short note a shared chat contributed to its project.

    Arguments:
        id: Unique note identifier.
        project_id: Identifier of the project the note belongs to.
        chat_id: Identifier of the chat the note came from, or None.
        content: The note text. Sealed at rest under store encryption.
        created_at: Unix timestamp (seconds) when the note was written.
        updated_at: Unix timestamp (seconds) of the last change.
        owner_edited: Whether the owner edited the note. Extraction and the cap
            merge never rewrite such a note.
        deleted: Whether the owner deleted the note. A deleted note is a
            tombstone that keeps its text, so a later extraction cannot write the
            same note back.
    """

    id: str
    project_id: ProjectId
    chat_id: ChatId | None
    content: str
    created_at: float
    updated_at: float
    owner_edited: bool = False
    deleted: bool = False


@dataclass(slots=True)
class Project:
    """A project that groups related chats and carries per-project overrides.

    A project's tool overrides are not a field here: they are its ``scope='project'``
    ``tool_policy`` rows, read through :meth:`ChatStore.project_tool_overrides`.

    Arguments:
        id: Unique project identifier.
        name: Human-readable project name.
        instructions: Project-level system instructions, or None.
        memory_overrides: Per-project memory sharing controls (memory.md section
            5). The empty default inherits every deployment memory knob.
        created_at: Unix timestamp (seconds) when the project was created.
    """

    id: ProjectId
    name: str
    instructions: str | None = None
    memory_overrides: MemoryOverrides = field(default_factory=MemoryOverrides)
    created_at: float = field(default_factory=time.time)


@dataclass(slots=True)
class ToolPolicy:
    """One tool's enablement and confirmation override at a single scope.

    This is a row of the ``tool_policy`` table (tools.md section 4.2). Scopes
    layer narrowest-wins (chat over project over global) when resolved into an
    effective enablement; a single row records only one scope's stated override.

    Arguments:
        tool_name: The tool's stable ``name`` from the registry (tools.md 1.1).
        scope: One of ``global``, ``project``, or ``chat``.
        scope_id: The project or chat id the override applies to. None for the
            ``global`` scope, required for ``project`` and ``chat``.
        enabled: Whether this scope enables the tool.
        confirm: A per-scope confirmation override (``always`` or ``never``), or
            None to inherit the tier default (section 5).
        updated_at: Unix timestamp (seconds), the last-write-wins key for sync.
    """

    tool_name: str
    scope: ToolScope
    scope_id: str | None = None
    enabled: bool = False
    confirm: ConfirmPolicy | None = None
    updated_at: float = field(default_factory=time.time)


@dataclass(frozen=True)
class ResolvedToolPolicy:
    """Tool policy rows applicable to one turn, kept apart by scope.

    Unlike :func:`resolve_enablement`, which collapses the layers into one
    verdict per tool, this keeps each scope's stated override so a caller can
    layer them itself. A confirm map holds only the rows whose ``confirm`` is
    not None.

    Arguments:
        enabled_chat: Tool name to enablement, from the chat's own rows.
        enabled_project: Tool name to enablement, from the project's rows.
        enabled_global: Tool name to enablement, from the global rows.
        confirm_chat: Tool name to confirmation override, from the chat's rows.
        confirm_project: Tool name to confirmation override, from the project's rows.
        confirm_global: Tool name to confirmation override, from the global rows.
    """

    enabled_chat: dict[str, bool]
    enabled_project: dict[str, bool]
    enabled_global: dict[str, bool]
    confirm_chat: dict[str, ConfirmPolicy]
    confirm_project: dict[str, ConfirmPolicy]
    confirm_global: dict[str, ConfirmPolicy]


def split_policies(
    policies: Iterable[ToolPolicy],
    *,
    project_id: ProjectId | None,
    chat_id: ChatId | None,
) -> ResolvedToolPolicy:
    """Split the applicable tool policy rows into per-scope maps.

    Rows for other projects or chats are dropped, using the same applicability
    rule as :func:`resolve_enablement`.

    Arguments:
        policies: Candidate policy rows across all scopes.
        project_id: The owning project's id, or None.
        chat_id: The chat's id, or None.

    Returns:
        The applicable rows, grouped by scope.
    """
    enabled: dict[str, dict[str, bool]] = {"chat": {}, "project": {}, "global": {}}
    confirm: dict[str, dict[str, ConfirmPolicy]] = {"chat": {}, "project": {}, "global": {}}
    for policy in policies:
        if not _policy_applies(policy, project_id, chat_id):
            continue
        enabled[policy.scope][policy.tool_name] = policy.enabled
        if policy.confirm is not None:
            confirm[policy.scope][policy.tool_name] = policy.confirm
    return ResolvedToolPolicy(
        enabled_chat=enabled["chat"],
        enabled_project=enabled["project"],
        enabled_global=enabled["global"],
        confirm_chat=confirm["chat"],
        confirm_project=confirm["project"],
        confirm_global=confirm["global"],
    )


def validate_tool_policy(scope: str, scope_id: str | None, confirm: str | None) -> None:
    """Validate a tool policy's scope, scope_id, and confirm against tools.md 4.2.

    Arguments:
        scope: The claimed scope; must be ``global``, ``project``, or ``chat``.
        scope_id: The scope's target id; must be null for ``global`` and set for
            ``project`` and ``chat``.
        confirm: The confirmation override; must be ``always``, ``never``, or
            None.

    Raises:
        ValueError: If the scope is unknown, the scope_id does not match the
            scope, or confirm is outside the section 5 vocabulary.
    """
    if scope not in _SCOPE_RANK:
        raise ValueError(f"unknown tool policy scope: {scope!r}")
    if scope == "global" and scope_id is not None:
        raise ValueError("global scope must not carry a scope_id")
    if scope != "global" and scope_id is None:
        raise ValueError(f"{scope} scope requires a scope_id")
    if confirm is not None and confirm not in _CONFIRM_VALUES:
        raise ValueError(f"invalid confirm override: {confirm!r}")


def resolve_enablement(
    policies: Iterable[ToolPolicy],
    *,
    project_id: ProjectId | None,
    chat_id: ChatId | None,
) -> dict[str, bool]:
    """Layer tool policies into effective per-tool enablement (tools.md 4.2).

    For each tool, the narrowest applicable scope wins: a chat override beats its
    project's, which beats the account-wide global. A tool with no applicable
    policy is absent from the result, so the caller reads it as off by default
    (design section 12).

    Arguments:
        policies: Candidate policy rows across all scopes.
        project_id: The owning project's id, or None.
        chat_id: The chat's id, or None.

    Returns:
        A mapping of tool name to effective enablement, one entry per tool that
        has at least one applicable policy.
    """
    winners: dict[str, ToolPolicy] = {}
    for policy in policies:
        if not _policy_applies(policy, project_id, chat_id):
            continue
        current = winners.get(policy.tool_name)
        if current is None or _SCOPE_RANK[policy.scope] > _SCOPE_RANK[current.scope]:
            winners[policy.tool_name] = policy
    return {name: policy.enabled for name, policy in winners.items()}


def _policy_applies(
    policy: ToolPolicy, project_id: ProjectId | None, chat_id: ChatId | None
) -> bool:
    """Return whether a policy row is in scope for a given project and chat."""
    if policy.scope == "global":
        return True
    if policy.scope == "project":
        return project_id is not None and policy.scope_id == project_id
    return chat_id is not None and policy.scope_id == chat_id


@dataclass(slots=True)
class Page[T]:
    """A page of list results with an opaque cursor to the next page.

    Arguments:
        items: The resource objects on this page, in the endpoint's ordering.
        next_cursor: Opaque cursor for the next page, or None when exhausted.
    """

    items: list[T]
    next_cursor: str | None = None


class NotesSwap(list[ProjectNote]):
    """What one :meth:`ChatStore.replace_chat_notes` call wrote.

    It is the list of notes the call added, in order, so a caller that only wants
    the adds reads it as a list, and it carries :attr:`retired`, the ids of the
    notes the call retired, so a caller can tell whether anything changed.

    Arguments:
        added: The notes added, in order.
        retired: The ids of the notes retired.
    """

    def __init__(self, added: Iterable[ProjectNote] = (), retired: Iterable[str] = ()) -> None:
        super().__init__(added)
        self.retired: tuple[str, ...] = tuple(sorted(retired))

    def changed(self) -> bool:
        """Whether the call added or retired any note.

        Returns:
            True when at least one note was added or retired.
        """
        return bool(self) or bool(self.retired)


class Unset:
    """Sentinel type distinguishing an omitted filter from an explicit None."""

    __slots__ = ()

    def __repr__(self) -> str:
        """Return a stable, readable representation for the sentinel."""
        return "UNSET"


# Singleton sentinel: ``list_chats(UNSET)`` means "no project filter" whereas
# ``list_chats(None)`` means "only chats with no project".
UNSET = Unset()


def encode_cursor(sort_at: float, item_id: str) -> str:
    """Encode an opaque pagination cursor from an item's sort key.

    The cursor is the base64url of a small JSON object holding the last item's
    ``(timestamp, id)`` pair, so every backend mints identical cursors and a
    cursor is meaningless to clients beyond passing it back unchanged. The
    timestamp is the one the listing sorts by: ``last_activity_at`` for chats,
    ``created_at`` for everything else.

    Arguments:
        sort_at: The item's sort timestamp (Unix seconds).
        item_id: The item's identifier.

    Returns:
        A URL-safe base64 cursor string.
    """
    payload = json.dumps({"t": sort_at, "id": item_id}, separators=(",", ":"))
    return base64.urlsafe_b64encode(payload.encode("utf-8")).decode("ascii")


def decode_cursor(cursor: str) -> tuple[float, str]:
    """Decode an opaque pagination cursor back into its sort key.

    Arguments:
        cursor: A cursor previously produced by :func:`encode_cursor`.

    Returns:
        The decoded ``(timestamp, id)`` pair.

    Raises:
        ValueError: If the cursor does not decode to a valid sort key.
    """
    try:
        raw = base64.urlsafe_b64decode(cursor.encode("ascii"))
        payload = json.loads(raw)
        return float(payload["t"]), str(payload["id"])
    except (ValueError, KeyError, TypeError) as exc:
        raise ValueError("invalid cursor") from exc


class ChatStore(ABC):
    """Abstract interface for chat and project persistence."""

    def close(self) -> None:  # noqa: B027 - an intentional optional no-op hook, not abstract
        """Release the store's backing resources (issue #312).

        A no-op by default so an in-memory store needs no teardown. A SQL-backed
        store overrides this to dispose its engine and release the open database
        connections, which is what lets a panic lock close the store and unmount
        the encrypted volume it lives on without a dirty crash.
        """

    # --- Projects ----------------------------------------------------------

    @abstractmethod
    def create_project(
        self,
        name: str,
        instructions: str | None = None,
        tool_overrides: dict[str, bool] | None = None,
        memory_overrides: MemoryOverrides | None = None,
    ) -> Project:
        """Create and persist a new project.

        Arguments:
            name: Human-readable project name.
            instructions: Optional project-level system instructions.
            tool_overrides: Optional per-project tool overrides, stored as
                project-scope policy rows; defaults to none.
            memory_overrides: Optional per-project memory controls; defaults to the
                inherit-everything override.

        Returns:
            The newly created project.
        """

    @abstractmethod
    def get_project(self, project_id: ProjectId) -> Project | None:
        """Fetch a project by identifier.

        Arguments:
            project_id: Identifier of the project to fetch.

        Returns:
            The project, or None if it does not exist.
        """

    @abstractmethod
    def list_projects(self, limit: int = 50, cursor: str | None = None) -> Page[Project]:
        """List projects, most recent first.

        Arguments:
            limit: Maximum number of projects to return.
            cursor: Opaque cursor from a previous page, or None for the first.

        Returns:
            A page of projects ordered by created_at then id, both descending.
        """

    @abstractmethod
    def update_project(
        self,
        project_id: ProjectId,
        name: str | Unset = UNSET,
        instructions: str | None | Unset = UNSET,
        tool_overrides: dict[str, bool] | Unset = UNSET,
        memory_overrides: MemoryOverrides | Unset = UNSET,
    ) -> Project:
        """Update a project's mutable fields, leaving the unnamed ones alone.

        Every field defaults to UNSET (leave unchanged) rather than to None, so a
        caller can clear ``instructions`` with an explicit None without that being
        indistinguishable from omitting it. ``id`` and ``created_at`` are immutable.

        Arguments:
            project_id: Identifier of the project to update.
            name: New name, or UNSET to leave it unchanged.
            instructions: New instructions, None to clear them, or UNSET to leave
                them unchanged.
            tool_overrides: The replacement override map (not a merge), or UNSET.
                Keys missing from it have their project-scope policy row deleted.
            memory_overrides: The replacement memory controls, or UNSET.

        Returns:
            The updated project.

        Raises:
            KeyError: If the project does not exist.
        """

    @abstractmethod
    def project_tool_overrides(self, project_id: ProjectId) -> dict[str, bool]:
        """Derive a project's tool override map from its project-scope policy rows.

        The map is a read-only view for API compatibility (``ProjectOut`` and the
        sync ``project`` record). The rows are the single source of truth; the
        legacy ``projects.tool_overrides`` column is neither read nor written.

        Arguments:
            project_id: Identifier of the project.

        Returns:
            Tool name to enabled, one entry per ``scope='project'`` row for the
            project. Empty when the project has no overrides or does not exist.
        """

    @abstractmethod
    def project_tool_overrides_many(
        self, project_ids: Sequence[ProjectId]
    ) -> dict[ProjectId, dict[str, bool]]:
        """Derive several projects' override maps in one read.

        The batched form of :meth:`project_tool_overrides`, so a listing renders a
        page of projects without one query per project.

        Arguments:
            project_ids: Identifiers of the projects.

        Returns:
            One entry per requested id, mapping tool name to enabled; an empty map
            for a project with no overrides or that does not exist.
        """

    @abstractmethod
    def delete_project(self, project_id: ProjectId) -> None:
        """Delete a project, cascading to everything scoped to it.

        Removes the project, every chat in it (and those chats' messages and
        chat-scoped tool policies), the project's notes (tombstones included), and
        the project-scoped tool policies. This is
        the cascade ``sync.md`` section 9.1 already ratifies for a replicated
        ``project`` delete, so the REST path and the sync path converge on the same
        result instead of diverging by which one carried the delete.

        Project-scoped *memories* are cascaded one layer up, at the route: they
        live in their own store (memory.md section 6) that this contract has no
        handle on.

        Arguments:
            project_id: Identifier of the project to delete.

        Raises:
            KeyError: If the project does not exist.
        """

    # --- Chats -------------------------------------------------------------

    @abstractmethod
    def create_chat(
        self,
        project_id: ProjectId | None = None,
        title: str | None = None,
        *,
        origin: ChatOrigin = "app",
        hidden: bool = False,
    ) -> Chat:
        """Create and persist a new chat, optionally within a project.

        A new chat is private (``shared`` off), unpinned, has no turns, and its
        ``last_activity_at`` is its ``created_at``.

        Arguments:
            project_id: Owning project, or None for a project-less chat.
            title: Optional chat title.
            origin: Where the chat started, ``app`` or ``wake``.
            hidden: Whether the chat starts out of the chat list (a wake chat).

        Returns:
            The newly created chat.

        Raises:
            KeyError: If project_id is given and does not exist, including a
                project deleted while the chat was being created.
            InvalidChatOrigin: If origin is neither ``app`` nor ``wake``.
        """

    @abstractmethod
    def get_chat(self, chat_id: ChatId) -> Chat | None:
        """Fetch a chat by identifier.

        Arguments:
            chat_id: Identifier of the chat to fetch.

        Returns:
            The chat with its frozen notes block, or None if it does not exist.
        """

    @abstractmethod
    def list_chats(
        self,
        project_id: ProjectId | None | Unset = UNSET,
        *,
        hidden: bool | Unset = UNSET,
        shared: bool | Unset = UNSET,
        limit: int = 50,
        cursor: str | None = None,
    ) -> Page[Chat]:
        """List chats, most recently active first, with optional filters.

        Arguments:
            project_id: UNSET for all chats, None for project-less chats only, or
                a project id to scope to that project.
            hidden: UNSET for hidden and listed chats alike, True for hidden chats
                only, False for listed chats only.
            shared: UNSET for shared and private chats alike, True for shared chats
                only, False for private chats only.
            limit: Maximum number of chats to return.
            cursor: Opaque cursor from a previous page, or None for the first. It
                encodes the last chat's ``(last_activity_at, id)``.

        Returns:
            A page of chats ordered by last_activity_at then id, both descending,
            each without its frozen notes block (``notes_block`` is None).
        """

    @abstractmethod
    def update_chat(
        self,
        chat_id: ChatId,
        *,
        pinned: bool | Unset = UNSET,
        hidden: bool | Unset = UNSET,
        shared: bool | Unset = UNSET,
        project_id: ProjectId | None | Unset = UNSET,
        default_project_id: ProjectId | None | Unset = UNSET,
    ) -> Chat | None:
        """Change a chat's flags or move it, leaving the unnamed fields alone.

        Every named field is written in one statement, so two concurrent updates
        never interleave: the last one to commit wins whole.

        Moving a chat (a ``project_id`` other than its current one, None included)
        makes it private and resets its extraction watermark and its own frozen
        notes block, since that block came from the old project. A ``shared``
        named in the same call wins over the reset. A move deletes every note the
        chat wrote, tombstones included, so none is left citing a chat in another
        project; making a shared chat private deletes its live notes and keeps its
        tombstones. When the chat fed the notes (it was shared or has live notes),
        every chat in the old project also loses its frozen notes block, so no chat
        keeps showing the removed notes. All of it is one transaction.

        Arguments:
            chat_id: Identifier of the chat to update.
            pinned: New pinned state, or UNSET.
            hidden: New hidden state, or UNSET.
            shared: New shared state, or UNSET.
            project_id: The project to move the chat to, None to move it out of
                any project, or UNSET to leave it where it is.
            default_project_id: The implicit default project (None when there is
                none yet), whose chats are not in a project. The store does not know
                it by itself, so a share must pass it; other changes may leave it
                UNSET.

        Returns:
            The updated chat, or None when the chat does not exist.

        Raises:
            TypeError: If ``shared`` is True and ``default_project_id`` is UNSET,
                checked before anything is read or written.
            KeyError: If project_id names a project that does not exist.
            ChatNotInProject: If ``shared`` is True and the chat, after any move in
                the same call, is in no project or in ``default_project_id``. The
                check reads the chat inside the writing transaction (locked, where
                the backend can), and nothing is written.
        """

    @abstractmethod
    def record_turn(
        self,
        chat_id: ChatId,
        *,
        at: float,
        promote_if_app_turn: bool,
        promote_after_user_turns: int,
    ) -> Chat:
        """Count a user turn on a chat and promote a hidden chat when it qualifies.

        Adds one to ``user_turns`` and moves ``last_activity_at`` up to ``at``
        (never back). A hidden chat is promoted (``hidden`` cleared) when
        ``promote_if_app_turn`` is set or the new turn count reaches
        ``promote_after_user_turns``. The count is incremented in the database,
        so concurrent turns are never lost.

        Arguments:
            chat_id: Identifier of the chat the turn belongs to.
            at: Unix timestamp of the turn.
            promote_if_app_turn: Whether the turn came from the app rather than
                the wake overlay, which promotes the chat at once.
            promote_after_user_turns: The turn count at which a hidden chat is
                promoted anyway.

        Returns:
            The updated chat.

        Raises:
            KeyError: If the chat does not exist.
        """

    @abstractmethod
    def start_notes_session(self, chat_id: ChatId, *, at: float) -> str | None:
        """Start a notes session: render the chat's project notes and freeze them.

        The block is rendered (:func:`~orchestrator.project_notes.render_notes_block`)
        from the live notes of the project the chat is in, read in the same
        transaction that freezes it, with the project locked where the backend can.
        So a note edited or deleted, or a move, can never slip in between the read
        and the freeze and leave a stale block, or another project's notes, on the
        chat for its session.

        Arguments:
            chat_id: Identifier of the chat.
            at: Unix timestamp the session started.

        Returns:
            The frozen block, or None when the chat's project has no live notes or
            the chat is in no project.

        Raises:
            KeyError: If the chat does not exist.
        """

    @abstractmethod
    def delete_chat(self, chat_id: ChatId) -> None:
        """Delete a chat, its messages, its notes, and its chat-scoped tool policies.

        When the chat fed its project's notes (it was shared or has live notes),
        every other chat in the project also loses its frozen notes block, in the
        same transaction, so their next turn re-reads the notes without this
        chat's.

        Arguments:
            chat_id: Identifier of the chat to delete.

        Raises:
            KeyError: If the chat does not exist.
        """

    @abstractmethod
    def rename_chat(self, chat_id: ChatId, title: str | None) -> Chat:
        """Set a chat's title (or clear it with None), returning the stored chat.

        Arguments:
            chat_id: Identifier of the chat to rename.
            title: The new title, or None to clear it.

        Returns:
            The updated chat.

        Raises:
            KeyError: If the chat does not exist.
        """

    @abstractmethod
    def replace_chat_title(self, chat_id: ChatId, expected: str | None, title: str) -> bool:
        """Set a chat's title only if it is still ``expected``, as one atomic step.

        The auto-title of a new chat (#396) swaps its stand-in for the model's title
        with this, so a rename that landed in between is never overwritten.

        Arguments:
            chat_id: Identifier of the chat to retitle.
            expected: The title the chat must still carry for the write to happen.
            title: The new title.

        Returns:
            True when the title was written; False when the chat's title had
            changed, or the chat no longer exists.
        """

    # --- Messages ----------------------------------------------------------

    @abstractmethod
    def append_message(
        self, chat_id: ChatId, message: Message, *, created_at: float | None = None
    ) -> Message:
        """Append a message to an existing chat.

        Assigns ``id`` (if unset) and ``chat_id``, persists the message, and
        returns the stored object. Messages list in ``created_at`` order, so a
        caller-supplied time places a late message among earlier ones.

        Arguments:
            chat_id: Identifier of the target chat.
            message: The message to append.
            created_at: The time to store it at, replacing ``message.created_at``,
                or None to keep the message's own (its creation time by default).

        Returns:
            The stored message, with id and chat_id populated.

        Raises:
            KeyError: If the chat does not exist.
        """

    @abstractmethod
    def append_turn_message(self, chat_id: ChatId, message: Message) -> tuple[Message, bool]:
        """Append a user message keyed by its turn id, once per chat.

        Like :meth:`append_message`, but ``message.turn_id`` must be set and a
        message with the same ``(chat_id, turn_id)`` already stored is returned
        instead of a second copy. Two callers racing on one key create exactly one
        row; the loser gets the winner's.

        Arguments:
            chat_id: Identifier of the target chat.
            message: The message to append, with ``turn_id`` set.

        Returns:
            The stored message and True when this call created it, or the earlier
            message and False when the key was already stored.

        Raises:
            KeyError: If the chat does not exist.
            ValueError: If ``message.turn_id`` is None.
        """

    @abstractmethod
    def record_local_turn(
        self,
        chat_id: ChatId,
        peer_id: str,
        turn_id: str,
        user_text: str,
        assistant_text: str,
        *,
        occurred_at: float,
    ) -> bool:
        """Store a phone-reported exchange once per ``(peer, turn id)``.

        In one transaction: claim ``(peer_id, turn_id)`` in the ledger, append the
        user message at ``occurred_at`` and the assistant message 1 ms later, and move
        the chat's ``last_activity_at`` up to ``occurred_at`` (never back). The
        exchange is not counted in ``user_turns`` and never promotes a hidden chat.
        Two callers racing on one key store exactly one exchange.

        Arguments:
            chat_id: Identifier of the chat the exchange belongs to.
            peer_id: The verified peer that sent it (empty when none was stamped).
            turn_id: The phone's id for the spoken turn.
            user_text: What the owner said.
            assistant_text: The reply the phone spoke.
            occurred_at: When it happened, already clamped by the caller.

        Returns:
            True when this call stored the exchange, False when the key was already
            held (nothing was written).

        Raises:
            KeyError: If the chat does not exist (the key stays free).
        """

    @abstractmethod
    def get_local_turn_chat(self, peer_id: str, turn_id: str) -> ChatId | None:
        """Return the chat a phone-reported turn was stored in, or None.

        Arguments:
            peer_id: The verified peer that sent the record.
            turn_id: The phone's id for the turn.

        Returns:
            The chat id, or None when no such record is held (or its chat is gone).
        """

    @abstractmethod
    def get_turn_reply(self, chat_id: ChatId, turn_id: str) -> TurnReply | None:
        """Return the assistant reply stored for a keyed turn, if any.

        Arguments:
            chat_id: Identifier of the chat.
            turn_id: The turn id of the user message.

        Returns:
            The text and finish reason of the assistant message that directly
            follows the keyed user message, or None when there is no such message or
            no reply yet. An unknown chat or turn id is None too.
        """

    @abstractmethod
    def list_turn_tool_calls(self, chat_id: ChatId, turn_id: str) -> dict[int, TurnToolCall]:
        """Return every tool call recorded for a keyed turn, by call index.

        Arguments:
            chat_id: Identifier of the chat.
            turn_id: The client's turn id.

        Returns:
            The recorded outcomes keyed by index; empty when none, or for an
            unknown chat.
        """

    @abstractmethod
    def get_turn_tool_call(self, chat_id: ChatId, turn_id: str, index: int) -> TurnToolCall | None:
        """Return the tool call recorded at a position in a turn, if any.

        Arguments:
            chat_id: Identifier of the chat.
            turn_id: The client's turn id.
            index: The call's position within the turn, counting from 0.

        Returns:
            The recorded outcome, or None.
        """

    @abstractmethod
    def put_turn_tool_call(
        self, chat_id: ChatId, turn_id: str, index: int, record: TurnToolCall
    ) -> None:
        """Record (or replace) the tool call at a position in a turn.

        Arguments:
            chat_id: Identifier of the chat.
            turn_id: The client's turn id.
            index: The call's position within the turn, counting from 0.
            record: The call and its outcome.

        Raises:
            KeyError: If the chat does not exist.
        """

    @abstractmethod
    def list_messages(
        self,
        chat_id: ChatId,
        limit: int = 50,
        cursor: str | None = None,
        *,
        after: float | None = None,
    ) -> Page[Message]:
        """List a chat's messages in chronological order.

        Arguments:
            chat_id: Identifier of the chat whose messages to list.
            limit: Maximum number of messages to return.
            cursor: Opaque cursor from a previous page, or None for the first.
            after: Only messages with a ``created_at`` strictly later than this,
                or None for all of them. Note extraction reads past its
                watermark this way, so it never loads (or decrypts) the messages
                it already read.

        Returns:
            A page of messages ordered by created_at then id, both ascending.

        Raises:
            KeyError: If the chat does not exist.
        """

    # --- Project notes -----------------------------------------------------

    @abstractmethod
    def add_note(self, project_id: ProjectId, chat_id: ChatId | None, content: str) -> ProjectNote:
        """Add a note to a project.

        Arguments:
            project_id: The project the note belongs to.
            chat_id: The chat the note came from, or None.
            content: The note text, stored on one line (:func:`note_text`).

        Returns:
            The new note, live and not owner-edited.

        Raises:
            KeyError: If the project, or a named chat, does not exist.
            ValueError: If the named chat is not in the project, so a note never
                cites a chat of another project, or the text is only whitespace.
        """

    @abstractmethod
    def list_notes(
        self, project_id: ProjectId, *, include_deleted: bool = False
    ) -> list[ProjectNote]:
        """List a project's notes, oldest first.

        Arguments:
            project_id: The project whose notes to list.
            include_deleted: Whether to include tombstones.

        Returns:
            The notes ordered by created_at then id, both ascending. Empty for a
            project with no notes or that does not exist.
        """

    @abstractmethod
    def get_note(self, note_id: str) -> ProjectNote | None:
        """Read one note by id, a tombstone included.

        Arguments:
            note_id: Identifier of the note.

        Returns:
            The note, or None when no such note exists.
        """

    @abstractmethod
    def edit_note(self, note_id: str, content: str) -> ProjectNote | None:
        """Replace a live note's text and mark it as the owner's.

        Every chat in the note's project loses its frozen notes block in the same
        transaction, so the next turn of each reads the edited text.

        Arguments:
            note_id: Identifier of the note.
            content: The new text, stored on one line (:func:`note_text`).

        Returns:
            The updated note, or None when the note does not exist or is a
            tombstone.

        Raises:
            ValueError: If the text is only whitespace.
        """

    @abstractmethod
    def tombstone_note(self, note_id: str) -> bool:
        """Delete a note, keeping it as a tombstone with its text.

        Every chat in the note's project loses its frozen notes block in the same
        transaction, so no chat keeps showing the deleted note. The tombstone is
        kept until its chat is deleted or moved, or its project is deleted; it is
        never pruned, so a note the owner deleted cannot be written back.

        Arguments:
            note_id: Identifier of the note.

        Returns:
            True when a live note became a tombstone; False when the note does not
            exist or already was one.
        """

    @abstractmethod
    def replace_chat_notes(
        self,
        chat_id: ChatId,
        keep_ids: set[str],
        add: list[str],
        *,
        expected_project_id: ProjectId,
        expected_watermark: float | None | Unset = UNSET,
        watermark: float | Unset = UNSET,
        retire_ids: Iterable[str] = (),
        expected_note_ids: set[str] | None = None,
    ) -> NotesSwap:
        """Swap a chat's extracted notes for a new set, as one transaction.

        Hard-deletes the chat's notes that are not owner-edited, not tombstones,
        and not in ``keep_ids``, then adds one note per ``add`` entry in
        ``expected_project_id``, each on one line, except an empty entry and an
        entry that matches a tombstone in that project (:func:`note_match_key`): a
        note the owner deleted is never written back. The chat is re-read (and
        locked, where the backend can) in the same transaction as the write, so an
        owner who made the chat private or moved it while an extraction ran is
        never overruled. The extraction's progress moves in the same transaction:
        the watermark is written only when the stored one is still the one the
        extraction started from, so a chat made private (which resets it and drops
        its notes) and shared again while an extraction ran is read again from the
        start rather than skipped past. Frozen notes blocks are left alone (an
        extraction add is not a removal).

        ``retire_ids`` deletes notes of any chat in the project in the same
        transaction, under the same project lock: each named note that is live,
        not owner-edited, from a chat, and whose chat is still shared in
        ``expected_project_id``. Any other id is skipped, so a note whose chat went
        private (its notes are gone anyway), an owner-edited note, and an unknown
        id are never an error. ``expected_note_ids`` makes the write conditional on
        the chat's own extracted notes (live, not owner-edited) being exactly that
        set, so a merge built from notes the owner edited or deleted meanwhile is
        refused rather than written beside them.

        Arguments:
            chat_id: The chat whose notes are replaced.
            keep_ids: Ids of the chat's notes to keep.
            add: The texts of the notes to add, in order.
            expected_project_id: The project the chat was in when the extraction
                read it.
            expected_watermark: The chat's ``notes_watermark`` when the extraction
                read it (None when it read from the start), or UNSET to leave the
                watermark alone. Given together with ``watermark``.
            watermark: The ``created_at`` of the newest message the extraction
                read, the chat's new watermark, or UNSET.
            retire_ids: Ids of notes in the project to delete as superseded.
            expected_note_ids: The chat's live, not owner-edited note ids the
                write was built from, or None to skip that check.

        Returns:
            The added notes, in ``add`` order, without the entries refused, as a
            :class:`NotesSwap` whose ``retired`` lists the ids of the notes it
            retired (the retires it skipped are left out).

        Raises:
            TypeError: If only one of ``expected_watermark`` and ``watermark`` is
                given, checked before anything is read or written.
            KeyError: If the chat does not exist (for example, it was deleted while
                an extraction ran). Nothing is written.
            NotesWriteRefused: If the chat is no longer shared, no longer in
                ``expected_project_id``, its watermark is not
                ``expected_watermark``, or its extracted notes are not
                ``expected_note_ids``. Nothing is written.
        """

    @abstractmethod
    def delete_chat_notes(self, chat_id: ChatId) -> None:
        """Remove a chat's live notes and reset its watermark, keeping its tombstones.

        This is what making a chat private does to its notes. The tombstones stay,
        so a note the owner deleted cannot come back if the chat is shared again;
        they go only with the chat (delete), its move, or its project's delete.
        When the chat fed its project's notes (it was shared or has live notes),
        every chat in the project also loses its frozen notes block, in the same
        transaction.

        Arguments:
            chat_id: Identifier of the chat.

        Raises:
            KeyError: If the chat does not exist.
        """

    # --- Tool policy -------------------------------------------------------

    @abstractmethod
    def set_tool_policy(
        self,
        tool_name: str,
        scope: ToolScope,
        scope_id: str | None,
        enabled: bool,
        confirm: ConfirmPolicy | None = None,
        updated_at: float | None = None,
    ) -> ToolPolicy:
        """Create or replace one tool policy at a scope (tools.md section 4.2).

        Upserts on the unique ``(tool_name, scope, scope_id)`` key: a second write
        to the same triple replaces the row rather than duplicating it.

        Arguments:
            tool_name: The tool's stable registry ``name``.
            scope: One of ``global``, ``project``, or ``chat``.
            scope_id: The project or chat id, or None for ``global``.
            enabled: Whether this scope enables the tool.
            confirm: A per-scope confirmation override, or None to inherit.
            updated_at: The last-write-wins timestamp; defaults to now when None.

        Returns:
            The stored policy.

        Raises:
            ValueError: If the scope, scope_id, or confirm value is invalid.
        """

    @abstractmethod
    def get_tool_policy(
        self, tool_name: str, scope: ToolScope, scope_id: str | None
    ) -> ToolPolicy | None:
        """Fetch one tool policy by its scope key.

        Arguments:
            tool_name: The tool's stable registry ``name``.
            scope: One of ``global``, ``project``, or ``chat``.
            scope_id: The project or chat id, or None for ``global``.

        Returns:
            The policy, or None if that triple has no override.
        """

    @abstractmethod
    def delete_tool_policy(self, tool_name: str, scope: ToolScope, scope_id: str | None) -> bool:
        """Remove one tool policy row by its scope key.

        Arguments:
            tool_name: The tool's stable registry ``name``.
            scope: One of ``global``, ``project``, or ``chat``.
            scope_id: The project or chat id, or None for ``global``.

        Returns:
            True when a row was removed, False when that triple had no override.
        """

    @abstractmethod
    def list_tool_policies(self) -> list[ToolPolicy]:
        """List every stored tool policy across all scopes.

        Returns:
            All policy rows, ordered deterministically by scope key.
        """

    @abstractmethod
    def resolve_tool_enablement(
        self,
        *,
        project_id: ProjectId | None = None,
        chat_id: ChatId | None = None,
    ) -> dict[str, bool]:
        """Resolve effective per-tool enablement for a project and chat.

        Layers the stored policies narrowest-wins (chat over project over global,
        tools.md section 4.2). A tool with no applicable policy is omitted, so the
        caller reads it as off by default. When ``chat_id`` is given but
        ``project_id`` is not, the chat's owning project is resolved so its
        overrides still apply.

        Arguments:
            project_id: The owning project's id, or None.
            chat_id: The chat's id, or None.

        Returns:
            A mapping of tool name to effective enablement.
        """

    @abstractmethod
    def resolve_tool_policy(
        self,
        *,
        project_id: ProjectId | None = None,
        chat_id: ChatId | None = None,
    ) -> ResolvedToolPolicy:
        """Read the applicable tool policy rows, kept apart by scope.

        One read of the rows that can apply to this turn: every global row, the
        given project's rows, and the given chat's rows. Rows for other projects
        or chats are excluded. As in :meth:`resolve_tool_enablement`, a ``chat_id``
        without a ``project_id`` resolves the chat's owning project.

        Arguments:
            project_id: The owning project's id, or None.
            chat_id: The chat's id, or None.

        Returns:
            The enablement and confirmation maps for each scope.
        """

    @abstractmethod
    def save_peer_caps(self, peer_id: str, caps: PeerCaps) -> None:
        """Keep a phone's newest ``caps.report``, replacing its older one.

        Arguments:
            peer_id: The phone's verified endpoint id.
            caps: The report's capability keys and Shizuku flag.
        """

    @abstractmethod
    def load_peer_caps(self) -> dict[str, PeerCaps]:
        """Read every phone's last saved ``caps.report``, keyed by peer id.

        Returns:
            The saved reports; empty when none was ever saved.
        """

    @abstractmethod
    def read_canary(self) -> str | None:
        """Read the store key canary envelope (issue #372).

        The canary is a known plaintext sealed with the session key through
        :func:`orchestrator.crypto.encrypt_with_key`. It is stored as plain text, not
        through a sealed column type, so it reads while the process is locked. It has
        no REST route and never enters the sync log.

        Returns:
            The ``sotto:enc:v1:`` envelope, or None when none was ever written.
        """

    @abstractmethod
    def write_canary(self, envelope: str) -> bool:
        """Store the canary only if none exists yet (insert-if-absent).

        Arguments:
            envelope: The sealed canary envelope.

        Returns:
            True when this call wrote it, False when a canary was already there (a
            racing unlock won) and nothing changed.
        """

    @abstractmethod
    def replace_canary(self, envelope: str) -> None:
        """Overwrite the canary, creating it when absent (key rotation, #468).

        Arguments:
            envelope: The sealed canary envelope under the new key.
        """

    @abstractmethod
    def replace_canary_if(self, expected: str, envelope: str) -> bool:
        """Overwrite the canary only while it still holds ``expected`` (compare-and-swap).

        Unlock repairs a damaged canary through this, so two racing unlocks cannot both
        win: the loser sees False and is held to whatever the winner wrote.

        Arguments:
            expected: The envelope text that was read and found damaged.
            envelope: The sealed canary envelope to store in its place.

        Returns:
            True when the row held ``expected`` and now holds ``envelope``; False when
            it was absent or already changed, in which case nothing was written.
        """

    @abstractmethod
    def rotate_sealed(
        self,
        old_key: bytes,
        new_key: bytes,
        *,
        before_commit: Callable[[], None] | None = None,
    ) -> dict[str, int]:
        """Re-encrypt every sealed value and the canary from ``old_key`` to ``new_key``.

        One transaction. Every column from the model metadata is rewritten (so a future
        sealed column is rotated without anyone listing it), values that are not
        well-formed envelopes are left alone, and before the commit every rewritten value
        is re-read and opened under ``new_key``, per-column counts are compared with the
        counts before, and the canary is opened under ``new_key``. Any failure rolls the
        whole transaction back and leaves the store untouched (issue #468).

        Arguments:
            old_key: The key the store is sealed under.
            new_key: The key to seal it under.
            before_commit: Called after verification, inside the transaction; raising
                aborts it.

        Returns:
            The number of values rewritten, keyed ``table.column`` (empty for a store
            that holds nothing sealed).

        Raises:
            RotationFailedError: When the rewrite or its verification failed.
        """

    def database_file(self) -> Path | None:
        """Return the SQLite file backing this store, or None (in-memory, Postgres)."""
        return None

    def snapshot_to(self, dest: Path) -> None:
        """Write a consistent copy of the database file to ``dest`` (SQLite only).

        Arguments:
            dest: An existing empty file to fill.

        Raises:
            NotImplementedError: For a backend with no database file.
        """
        raise NotImplementedError

    @abstractmethod
    def sealed_samples(self) -> list[str]:
        """Return real sealed values from every sealed column, raw and undecrypted.

        Used to prove an offered key on a store that has no canary (issue #372). A few
        of the newest and of the oldest values per sealed column (a bounded number, so a
        store mixing two keys shows both), across every
        column typed ``EncryptedText`` or ``EncryptedJSON``, so a store holding only audit
        or grant rows still has evidence. Only well-formed ``sotto:enc:v1:`` envelopes are
        returned (case-sensitive prefix, valid base64, at least nonce plus tag), so a
        stray plaintext row is never evidence. Reads the stored text directly, so it
        works while locked and a wrong key cannot error inside a column type.

        Returns:
            The envelopes, the newest first then the oldest within each column; empty
            when the store holds no sealed value (including every in-memory store).
        """


# What a chat's notes lose: everything it wrote (a move), or its live notes only,
# keeping the tombstones so a deleted note stays deleted (made private).
type NotesDrop = Literal["all", "live"]


def note_match_key(text: str) -> str:
    """Normalize a note's text for matching it against a tombstone.

    Two texts that differ only in letter case or in runs of whitespace match, so a
    later extraction cannot bring a deleted note back by changing its spacing.

    Arguments:
        text: The note text.

    Returns:
        The text with its whitespace collapsed to single spaces and case folded.
    """
    return one_line(text).casefold()


def drop_tombstoned(add: Iterable[str], tombstones: Iterable[str]) -> list[str]:
    """Keep only the new note texts that match no tombstone.

    Arguments:
        add: The texts an extraction would add, in order.
        tombstones: The texts of the project's deleted notes.

    Returns:
        The texts of ``add`` that match none of ``tombstones``, in order.
    """
    refused = {note_match_key(text) for text in tombstones}
    return [text for text in add if note_match_key(text) not in refused]


def note_text(content: str) -> str:
    """Return the text a note is stored with: one line, never empty.

    Arguments:
        content: The note text as given.

    Returns:
        The text on one line (:func:`~orchestrator.project_notes.one_line`).

    Raises:
        ValueError: If nothing but whitespace is left.
    """
    text = one_line(content)
    if not text:
        raise ValueError("a note needs some text")
    return text


def notes_to_add(add: Iterable[str]) -> list[str]:
    """Put an extraction's new notes on one line each, dropping the empty ones.

    Arguments:
        add: The texts an extraction would add, in order.

    Returns:
        The non-empty texts on one line, in order.
    """
    return [text for text in (one_line(content) for content in add) if text]


def _feeds_notes(chat: Chat, has_live_notes: Callable[[], bool]) -> bool:
    """Whether a chat's notes may sit in its project's frozen notes blocks.

    Arguments:
        chat: The chat as currently stored.
        has_live_notes: Reads whether the chat has any note that is not a
            tombstone; called only when the chat is not shared.

    Returns:
        True when removing the chat's notes must also clear the project's frozen
        blocks.
    """
    return chat.shared or has_live_notes()


def _check_notes_write(
    chat: Chat,
    expected_project_id: ProjectId,
    expected_watermark: float | None | Unset = UNSET,
) -> None:
    """Refuse an extraction write for a chat the owner changed meanwhile.

    Arguments:
        chat: The chat as currently stored, read in the writing transaction.
        expected_project_id: The project the extraction read the chat in.
        expected_watermark: The watermark the extraction started reading from, or
            UNSET when the write does not move the watermark.

    Raises:
        NotesWriteRefused: If the chat is not shared, not in that project, or its
            watermark is not the one the extraction started from (it was made
            private, which resets it, and maybe shared again).
    """
    if not chat.shared:
        raise NotesWriteRefused(f"chat {chat.id} is not shared")
    if chat.project_id != expected_project_id:
        raise NotesWriteRefused(f"chat {chat.id} is no longer in project {expected_project_id}")
    # Exact float comparison on purpose: the expected value is a watermark the
    # caller read back from this store, which round-trips it unchanged.
    if not isinstance(expected_watermark, Unset) and chat.notes_watermark != expected_watermark:
        raise NotesWriteRefused(f"chat {chat.id} was reset since the extraction read it")


def check_expected_notes(chat_id: ChatId, actual: set[str], expected: set[str] | None) -> None:
    """Refuse a notes write built from a set of notes that has changed since.

    Arguments:
        chat_id: The chat whose notes are written.
        actual: The chat's live, not owner-edited note ids, read in the writing
            transaction.
        expected: The ids the write was built from, or None for no check.

    Raises:
        NotesWriteRefused: If ``expected`` is given and differs from ``actual``.
    """
    if expected is not None and actual != expected:
        raise NotesWriteRefused(f"the notes of chat {chat_id} changed since they were read")


def retirable(note: ProjectNote, chat: Chat | None, project_id: ProjectId) -> bool:
    """Whether an extraction may retire a note as superseded.

    Arguments:
        note: The note, as stored.
        chat: The note's source chat as stored, or None.
        project_id: The project the extraction writes in.

    Returns:
        True for a live, not owner-edited note of ``project_id`` whose source chat
        is still shared in that project.
    """
    return (
        not note.deleted
        and not note.owner_edited
        and note.project_id == project_id
        and chat is not None
        and chat.shared
        and chat.project_id == project_id
    )


def require_watermark_pair(
    expected_watermark: float | None | Unset, watermark: float | Unset
) -> None:
    """Check that a notes write moves the watermark with its check, or not at all.

    Arguments:
        expected_watermark: The watermark the extraction started from, or UNSET.
        watermark: The watermark to write, or UNSET.

    Raises:
        TypeError: If exactly one of the two is given.
    """
    if isinstance(expected_watermark, Unset) != isinstance(watermark, Unset):
        raise TypeError("replace_chat_notes needs expected_watermark and watermark together")


def _check_note_chat(chat: Chat, project_id: ProjectId) -> None:
    """Refuse a note that names a chat outside the note's project.

    Arguments:
        chat: The chat the note names, as currently stored.
        project_id: The project the note is for.

    Raises:
        ValueError: If the chat is in another project or in none.
    """
    if chat.project_id != project_id:
        raise ValueError(f"chat {chat.id} is not in project {project_id}")


def _check_origin(origin: str) -> None:
    """Reject an origin other than ``app`` or ``wake``.

    Arguments:
        origin: The claimed chat origin.

    Raises:
        InvalidChatOrigin: If the origin is unknown.
    """
    if origin not in CHAT_ORIGINS:
        raise InvalidChatOrigin(f"unknown chat origin: {origin!r}")


def require_default_project_id(
    shared: bool | Unset, default_project_id: ProjectId | None | Unset
) -> ProjectId | None:
    """Return the default project id an :meth:`ChatStore.update_chat` call works with.

    A share is refused for a chat in the default project, which only the caller
    knows. Defaulting it to None would quietly treat the default project as a real
    one and let such a chat be shared, so a share without it is a programming error.

    Arguments:
        shared: The call's new shared state, or UNSET.
        default_project_id: The id the caller passed, None when there is no default
            project yet, or UNSET when it passed nothing.

    Returns:
        The default project's id, or None when there is none or it was not passed
        (which only a call that does not share may do).

    Raises:
        TypeError: If ``shared`` is True and ``default_project_id`` is UNSET.
    """
    if isinstance(default_project_id, Unset):
        if shared is True:
            raise TypeError("update_chat(shared=True) needs default_project_id")
        return None
    return default_project_id


@dataclass(slots=True)
class ChatUpdatePlan:
    """What one :meth:`ChatStore.update_chat` call writes, worked out before it writes.

    Arguments:
        values: The chat's column names and their new values.
        drop: The chat's notes to delete in the same transaction: every row it
            wrote (``"all"``, a move) or its live notes (``"live"``, made
            private), or None to keep them.
        clear_blocks: Whether every chat in the chat's current (pre-move) project
            loses its frozen notes block, because the chat's notes may be in it.
    """

    values: dict[str, object]
    drop: NotesDrop | None = None
    clear_blocks: bool = False


def plan_chat_update(
    chat: Chat,
    pinned: bool | Unset,
    hidden: bool | Unset,
    shared: bool | Unset,
    project_id: ProjectId | None | Unset,
    *,
    has_live_notes: Callable[[], bool],
    default_project_id: ProjectId | None = None,
) -> ChatUpdatePlan:
    """Work out what one :meth:`ChatStore.update_chat` call writes.

    Shared by every backend so the move and privacy rules are defined once. A
    move (a project other than the current one) resets ``shared`` and the chat's
    own frozen notes session. A move, or a shared chat turning private, resets the
    watermark and removes the chat's notes: every note it wrote on a move,
    tombstones included, so none is left citing a chat in another project; its
    live notes only when it turns private, so its tombstones keep a deleted note
    deleted if it is shared again. When the chat fed the notes (it was shared or
    has live notes), its project's frozen blocks are cleared too.

    Arguments:
        chat: The chat as currently stored.
        pinned: New pinned state, or UNSET.
        hidden: New hidden state, or UNSET.
        shared: New shared state, or UNSET.
        project_id: Target project (None for out of any project), or UNSET.
        has_live_notes: Reads whether the chat has any note that is not a
            tombstone; called only for a move of a private chat, the one case that
            needs it, so a pin or a keep reads no notes.
        default_project_id: The implicit default project, or None.

    Returns:
        The plan: the values to write, the notes to drop, and whether to clear the
        project's frozen blocks.

    Raises:
        ChatNotInProject: If ``shared`` is True and the chat ends up in no project
            or in the default one.
    """
    values: dict[str, object] = {}
    if not isinstance(pinned, Unset):
        values["pinned"] = pinned
    if not isinstance(hidden, Unset):
        values["hidden"] = hidden
    moved = not isinstance(project_id, Unset) and project_id != chat.project_id
    if shared is True:
        landing = project_id if moved else chat.project_id
        if landing is None or landing == default_project_id:
            raise ChatNotInProject(f"chat {chat.id} is not in a project, so it cannot be shared")
    if moved:
        values["project_id"] = project_id
        values["shared"] = False
        values["notes_block"] = None
        values["notes_session_at"] = None
    if not isinstance(shared, Unset):
        values["shared"] = shared
    plan = ChatUpdatePlan(values)
    if moved or (chat.shared and values.get("shared") is False):
        values["notes_watermark"] = None
        plan.drop = "all" if moved else "live"
        plan.clear_blocks = _feeds_notes(chat, has_live_notes)
    return plan


def _paginate[T](
    rows: list[T],
    key: object,
    limit: int,
    cursor: str | None,
    *,
    descending: bool,
) -> Page[T]:
    """Slice a fully ordered list into a page, honoring an opaque cursor.

    Arguments:
        rows: The rows already sorted in the endpoint's final order.
        key: Callable mapping a row to its ``(timestamp, id)`` sort key.
        limit: Maximum number of rows on the page.
        cursor: Opaque cursor from a previous page, or None.
        descending: Whether the ordering is descending (projects, chats) or
            ascending (messages); selects the cursor comparison direction.

    Returns:
        The page of rows after the cursor, with a next_cursor when more remain.
    """
    start = 0
    if cursor is not None:
        bound = decode_cursor(cursor)
        for index, row in enumerate(rows):
            row_key = key(row)  # type: ignore[operator]
            after = row_key < bound if descending else row_key > bound
            if after:
                start = index
                break
        else:
            start = len(rows)

    window = rows[start : start + limit]
    has_more = start + limit < len(rows)
    next_cursor = None
    if has_more and window:
        last_at, last_id = key(window[-1])  # type: ignore[operator]
        next_cursor = encode_cursor(last_at, last_id)
    return Page(items=window, next_cursor=next_cursor)


class InMemoryChatStore(ChatStore):
    """In-memory implementation of ChatStore for development and tests.

    Every write runs under one lock, and so does every read that walks a table, so
    two threads never interleave a write's fields or iterate a table another thread
    is changing (the SQL backends get this from their transactions). Every object
    a method returns is a copy, so a caller changing it never changes the store.
    The one thing a copy shares is a chat's ``messages`` list, this backend's own
    storage, which callers read through :meth:`list_messages` (copies) instead.
    """

    def __init__(self) -> None:
        """Initialize empty project, chat, note, and tool-policy tables."""
        self._projects: dict[ProjectId, Project] = {}
        self._chats: dict[ChatId, Chat] = {}
        self._notes: dict[str, ProjectNote] = {}
        self._tool_policies: dict[tuple[str, str, str | None], ToolPolicy] = {}
        self._turn_tool_calls: dict[tuple[ChatId, str, int], TurnToolCall] = {}
        # (peer id, turn id) -> chat id, the phone-reported turn ledger.
        self._local_turns: dict[tuple[str, str], ChatId] = {}
        self._lock = threading.RLock()
        self._canary: str | None = None
        self._peer_caps: dict[str, PeerCaps] = {}

    def create_project(
        self,
        name: str,
        instructions: str | None = None,
        tool_overrides: dict[str, bool] | None = None,
        memory_overrides: MemoryOverrides | None = None,
    ) -> Project:
        """Create and persist a new project. See ChatStore.create_project."""
        project = Project(
            id=str(uuid.uuid4()),
            name=name,
            instructions=instructions,
            memory_overrides=memory_overrides or MemoryOverrides(),
        )
        with self._lock:
            self._projects[project.id] = project
            self._replace_project_overrides(project.id, tool_overrides or {})
            return dataclasses.replace(project)

    def get_project(self, project_id: ProjectId) -> Project | None:
        """Fetch a project by identifier. See ChatStore.get_project."""
        with self._lock:
            project = self._projects.get(project_id)
            return dataclasses.replace(project) if project is not None else None

    def list_projects(self, limit: int = 50, cursor: str | None = None) -> Page[Project]:
        """List projects, most recent first. See ChatStore.list_projects."""
        with self._lock:
            rows = sorted(
                (dataclasses.replace(p) for p in self._projects.values()),
                key=lambda p: (p.created_at, p.id),
                reverse=True,
            )
        return _paginate(rows, lambda p: (p.created_at, p.id), limit, cursor, descending=True)

    def update_project(
        self,
        project_id: ProjectId,
        name: str | Unset = UNSET,
        instructions: str | None | Unset = UNSET,
        tool_overrides: dict[str, bool] | Unset = UNSET,
        memory_overrides: MemoryOverrides | Unset = UNSET,
    ) -> Project:
        """Update a project's mutable fields. See ChatStore.update_project."""
        with self._lock:
            project = self._projects.get(project_id)
            if project is None:
                raise KeyError(f"unknown project: {project_id}")
            if not isinstance(name, Unset):
                project.name = name
            if not isinstance(instructions, Unset):
                project.instructions = instructions
            if not isinstance(tool_overrides, Unset):
                self._replace_project_overrides(project_id, tool_overrides)
            if not isinstance(memory_overrides, Unset):
                project.memory_overrides = memory_overrides
            return dataclasses.replace(project)

    def project_tool_overrides(self, project_id: ProjectId) -> dict[str, bool]:
        """Derive the override map from project-scope rows. See ChatStore."""
        with self._lock:
            return {
                policy.tool_name: policy.enabled
                for policy in self._tool_policies.values()
                if policy.scope == "project" and policy.scope_id == project_id
            }

    def project_tool_overrides_many(
        self, project_ids: Sequence[ProjectId]
    ) -> dict[ProjectId, dict[str, bool]]:
        """Derive several override maps in one pass. See ChatStore."""
        wanted = set(project_ids)
        out: dict[ProjectId, dict[str, bool]] = {project_id: {} for project_id in project_ids}
        with self._lock:
            for policy in self._tool_policies.values():
                if policy.scope == "project" and policy.scope_id in wanted:
                    out[policy.scope_id][policy.tool_name] = policy.enabled
        return out

    def _replace_project_overrides(self, project_id: ProjectId, overrides: dict[str, bool]) -> None:
        """Make the project's policy rows exactly ``overrides`` (a replacement).

        A kept tool keeps its row's ``confirm`` override; a tool missing from the
        map has its row deleted, which means inherit. The caller holds the lock.
        """
        for key in [
            k
            for k in self._tool_policies
            if k[1] == "project" and k[2] == project_id and k[0] not in overrides
        ]:
            del self._tool_policies[key]
        for tool_name, enabled in overrides.items():
            existing = self._tool_policies.get((tool_name, "project", project_id))
            if existing is not None and existing.enabled == enabled:
                continue
            self.set_tool_policy(
                tool_name,
                "project",
                project_id,
                enabled,
                confirm=existing.confirm if existing else None,
            )

    def delete_project(self, project_id: ProjectId) -> None:
        """Delete a project and everything scoped to it. See ChatStore.delete_project."""
        with self._lock:
            if project_id not in self._projects:
                raise KeyError(f"unknown project: {project_id}")
            del self._projects[project_id]
            # Reuse delete_chat so the per-chat cascade (messages, chat-scoped
            # policies) is defined once and cannot drift from the single-chat path.
            for chat_id in [c.id for c in self._chats.values() if c.project_id == project_id]:
                self.delete_chat(chat_id)
            for note_id in [n.id for n in self._notes.values() if n.project_id == project_id]:
                del self._notes[note_id]
            for key in [k for k in self._tool_policies if k[1] == "project" and k[2] == project_id]:
                del self._tool_policies[key]

    def create_chat(
        self,
        project_id: ProjectId | None = None,
        title: str | None = None,
        *,
        origin: ChatOrigin = "app",
        hidden: bool = False,
    ) -> Chat:
        """Create and persist a new chat. See ChatStore.create_chat."""
        _check_origin(origin)
        with self._lock:
            if project_id is not None and project_id not in self._projects:
                raise KeyError(f"unknown project: {project_id}")
            chat = Chat(
                id=str(uuid.uuid4()),
                project_id=project_id,
                title=title,
                origin=origin,
                hidden=hidden,
            )
            self._chats[chat.id] = chat
            return _chat_copy(chat)

    def get_chat(self, chat_id: ChatId) -> Chat | None:
        """Fetch a chat by identifier. See ChatStore.get_chat."""
        with self._lock:
            chat = self._chats.get(chat_id)
            # The one read that carries the frozen notes block, so not _chat_copy.
            return dataclasses.replace(chat) if chat is not None else None

    def list_chats(
        self,
        project_id: ProjectId | None | Unset = UNSET,
        *,
        hidden: bool | Unset = UNSET,
        shared: bool | Unset = UNSET,
        limit: int = 50,
        cursor: str | None = None,
    ) -> Page[Chat]:
        """List chats, most recently active first. See ChatStore.list_chats."""
        with self._lock:
            chats = list(self._chats.values())
            if not isinstance(project_id, Unset):
                chats = [c for c in chats if c.project_id == project_id]
            if not isinstance(hidden, Unset):
                chats = [c for c in chats if c.hidden == hidden]
            if not isinstance(shared, Unset):
                chats = [c for c in chats if c.shared == shared]
            rows = sorted(
                (_chat_copy(c) for c in chats),
                key=lambda c: (c.last_activity_at, c.id),
                reverse=True,
            )
        return _paginate(rows, lambda c: (c.last_activity_at, c.id), limit, cursor, descending=True)

    def update_chat(
        self,
        chat_id: ChatId,
        *,
        pinned: bool | Unset = UNSET,
        hidden: bool | Unset = UNSET,
        shared: bool | Unset = UNSET,
        project_id: ProjectId | None | Unset = UNSET,
        default_project_id: ProjectId | None | Unset = UNSET,
    ) -> Chat | None:
        """Change a chat's flags or move it. See ChatStore.update_chat."""
        default_id = require_default_project_id(shared, default_project_id)
        with self._lock:
            chat = self._chats.get(chat_id)
            if chat is None:
                return None
            if (
                not isinstance(project_id, Unset)
                and project_id is not None
                and project_id not in self._projects
            ):
                raise KeyError(f"unknown project: {project_id}")
            plan = plan_chat_update(
                chat,
                pinned,
                hidden,
                shared,
                project_id,
                has_live_notes=lambda: self._has_live_notes(chat_id),
                default_project_id=default_id,
            )
            if plan.drop is not None:
                self._delete_notes_of(chat_id, plan.drop)
            if plan.clear_blocks and chat.project_id is not None:
                self._clear_frozen_blocks(chat.project_id)
            for name, value in plan.values.items():
                setattr(chat, name, value)
            return _chat_copy(chat)

    def record_turn(
        self,
        chat_id: ChatId,
        *,
        at: float,
        promote_if_app_turn: bool,
        promote_after_user_turns: int,
    ) -> Chat:
        """Count a user turn on a chat. See ChatStore.record_turn."""
        with self._lock:
            chat = self._chats.get(chat_id)
            if chat is None:
                raise KeyError(f"unknown chat: {chat_id}")
            chat.user_turns += 1
            chat.last_activity_at = max(chat.last_activity_at, at)
            if promote_if_app_turn or chat.user_turns >= promote_after_user_turns:
                chat.hidden = False
            return _chat_copy(chat)

    def start_notes_session(self, chat_id: ChatId, *, at: float) -> str | None:
        """Render and freeze a chat's notes block. See ChatStore.start_notes_session."""
        with self._lock:
            chat = self._chats.get(chat_id)
            if chat is None:
                raise KeyError(f"unknown chat: {chat_id}")
            block = None
            if chat.project_id is not None:
                block = render_notes_block(
                    n for n in self._notes.values() if n.project_id == chat.project_id
                )
            chat.notes_block = block
            chat.notes_session_at = at
            return block

    def delete_chat(self, chat_id: ChatId) -> None:
        """Delete a chat and everything scoped to it. See ChatStore.delete_chat."""
        with self._lock:
            chat = self._chats.get(chat_id)
            if chat is None:
                raise KeyError(f"unknown chat: {chat_id}")
            if _feeds_notes(chat, lambda: self._has_live_notes(chat_id)):
                self._drop_chat_notes(chat, "all")
            else:
                self._delete_notes_of(chat_id, "all")
            # The chat owns its messages inline, so dropping it removes them too.
            del self._chats[chat_id]
            for key in [k for k in self._tool_policies if k[1] == "chat" and k[2] == chat_id]:
                del self._tool_policies[key]
            for call_key in [k for k in self._turn_tool_calls if k[0] == chat_id]:
                del self._turn_tool_calls[call_key]
            for local_key in [k for k, v in self._local_turns.items() if v == chat_id]:
                del self._local_turns[local_key]

    def rename_chat(self, chat_id: ChatId, title: str | None) -> Chat:
        """Set a chat's title. See ChatStore.rename_chat."""
        with self._lock:
            chat = self._chats.get(chat_id)
            if chat is None:
                raise KeyError(f"unknown chat: {chat_id}")
            chat.title = title
            return _chat_copy(chat)

    def replace_chat_title(self, chat_id: ChatId, expected: str | None, title: str) -> bool:
        """Swap a chat's title if unchanged. See ChatStore.replace_chat_title."""
        with self._lock:
            chat = self._chats.get(chat_id)
            if chat is None or chat.title != expected:
                return False
            chat.title = title
            return True

    def append_message(
        self, chat_id: ChatId, message: Message, *, created_at: float | None = None
    ) -> Message:
        """Append a message to a chat. See ChatStore.append_message."""
        with self._lock:
            chat = self._chats.get(chat_id)
            if chat is None:
                raise KeyError(f"unknown chat: {chat_id}")
            if not message.id:
                message.id = str(uuid.uuid4())
            message.chat_id = chat_id
            if created_at is not None:
                message.created_at = created_at
            chat.messages.append(dataclasses.replace(message, activity=_copy_activity(message)))
            return dataclasses.replace(message, activity=_copy_activity(message))

    def append_turn_message(self, chat_id: ChatId, message: Message) -> tuple[Message, bool]:
        """Append a keyed user message once. See ChatStore.append_turn_message."""
        if message.turn_id is None:
            raise ValueError("a turn message needs a turn_id")
        with self._lock:
            chat = self._chats.get(chat_id)
            if chat is None:
                raise KeyError(f"unknown chat: {chat_id}")
            for existing in chat.messages:
                if existing.turn_id == message.turn_id:
                    return dataclasses.replace(existing, activity=_copy_activity(existing)), False
            return self.append_message(chat_id, message), True

    def record_local_turn(
        self,
        chat_id: ChatId,
        peer_id: str,
        turn_id: str,
        user_text: str,
        assistant_text: str,
        *,
        occurred_at: float,
    ) -> bool:
        """Store a phone-reported exchange once. See ChatStore.record_local_turn."""
        with self._lock:
            chat = self._chats.get(chat_id)
            if chat is None:
                raise KeyError(f"unknown chat: {chat_id}")
            if (peer_id, turn_id) in self._local_turns:
                return False
            self._local_turns[(peer_id, turn_id)] = chat_id
            self.append_message(
                chat_id, Message(role="user", content=user_text), created_at=occurred_at
            )
            self.append_message(
                chat_id,
                Message(
                    role="assistant",
                    content=assistant_text,
                    activity=[local_served_item()],
                ),
                created_at=occurred_at + LOCAL_TURN_REPLY_OFFSET_S,
            )
            chat.last_activity_at = max(chat.last_activity_at, occurred_at)
            return True

    def get_local_turn_chat(self, peer_id: str, turn_id: str) -> ChatId | None:
        """Return the chat a phone-reported turn landed in. See ChatStore."""
        with self._lock:
            return self._local_turns.get((peer_id, turn_id))

    def get_turn_reply(self, chat_id: ChatId, turn_id: str) -> TurnReply | None:
        """Return the stored reply of a keyed turn. See ChatStore.get_turn_reply."""
        with self._lock:
            chat = self._chats.get(chat_id)
            if chat is None:
                return None
            ordered = sorted(chat.messages, key=lambda m: (m.created_at, m.id))
            for position, existing in enumerate(ordered):
                if existing.turn_id == turn_id:
                    after = ordered[position + 1 :]
                    if after and after[0].role == "assistant":
                        return TurnReply(
                            after[0].content,
                            after[0].finish_reason,
                            copy.deepcopy(after[0].activity),
                        )
                    return None
            return None

    def list_turn_tool_calls(self, chat_id: ChatId, turn_id: str) -> dict[int, TurnToolCall]:
        """Return a keyed turn's recorded calls. See ChatStore.list_turn_tool_calls."""
        with self._lock:
            return {
                key[2]: copy.deepcopy(record)
                for key, record in self._turn_tool_calls.items()
                if key[0] == chat_id and key[1] == turn_id
            }

    def get_turn_tool_call(self, chat_id: ChatId, turn_id: str, index: int) -> TurnToolCall | None:
        """Return a recorded tool call. See ChatStore.get_turn_tool_call."""
        with self._lock:
            record = self._turn_tool_calls.get((chat_id, turn_id, index))
            return None if record is None else copy.deepcopy(record)

    def put_turn_tool_call(
        self, chat_id: ChatId, turn_id: str, index: int, record: TurnToolCall
    ) -> None:
        """Record a tool call. See ChatStore.put_turn_tool_call."""
        with self._lock:
            if chat_id not in self._chats:
                raise KeyError(f"unknown chat: {chat_id}")
            self._turn_tool_calls[(chat_id, turn_id, index)] = copy.deepcopy(record)

    def list_messages(
        self,
        chat_id: ChatId,
        limit: int = 50,
        cursor: str | None = None,
        *,
        after: float | None = None,
    ) -> Page[Message]:
        """List a chat's messages chronologically. See ChatStore.list_messages."""
        with self._lock:
            chat = self._chats.get(chat_id)
            if chat is None:
                raise KeyError(f"unknown chat: {chat_id}")
            rows = sorted(
                (
                    dataclasses.replace(m, activity=_copy_activity(m))
                    for m in chat.messages
                    if after is None or m.created_at > after
                ),
                key=lambda m: (m.created_at, m.id),
            )
        return _paginate(rows, lambda m: (m.created_at, m.id), limit, cursor, descending=False)

    def add_note(self, project_id: ProjectId, chat_id: ChatId | None, content: str) -> ProjectNote:
        """Add a note to a project. See ChatStore.add_note."""
        with self._lock:
            if project_id not in self._projects:
                raise KeyError(f"unknown project: {project_id}")
            if chat_id is not None:
                chat = self._chats.get(chat_id)
                if chat is None:
                    raise KeyError(f"unknown chat: {chat_id}")
                _check_note_chat(chat, project_id)
            return dataclasses.replace(self._insert_note(project_id, chat_id, note_text(content)))

    def _insert_note(
        self, project_id: ProjectId, chat_id: ChatId | None, content: str
    ) -> ProjectNote:
        """Store a new live note with no owner checks. The caller holds the lock."""
        now = time.time()
        note = ProjectNote(
            id=str(uuid.uuid4()),
            project_id=project_id,
            chat_id=chat_id,
            content=content,
            created_at=now,
            updated_at=now,
        )
        self._notes[note.id] = note
        return note

    def list_notes(
        self, project_id: ProjectId, *, include_deleted: bool = False
    ) -> list[ProjectNote]:
        """List a project's notes, oldest first. See ChatStore.list_notes."""
        with self._lock:
            notes = [
                dataclasses.replace(n)
                for n in self._notes.values()
                if n.project_id == project_id and (include_deleted or not n.deleted)
            ]
        return sorted(notes, key=lambda n: (n.created_at, n.id))

    def get_note(self, note_id: str) -> ProjectNote | None:
        """Read one note by id. See ChatStore.get_note."""
        with self._lock:
            note = self._notes.get(note_id)
            return dataclasses.replace(note) if note is not None else None

    def edit_note(self, note_id: str, content: str) -> ProjectNote | None:
        """Replace a note's text as the owner. See ChatStore.edit_note."""
        text = note_text(content)
        with self._lock:
            note = self._notes.get(note_id)
            if note is None or note.deleted:
                return None
            note.content = text
            note.owner_edited = True
            note.updated_at = max(note.updated_at, time.time())
            self._clear_frozen_blocks(note.project_id)
            return dataclasses.replace(note)

    def tombstone_note(self, note_id: str) -> bool:
        """Delete a note, keeping a tombstone. See ChatStore.tombstone_note."""
        with self._lock:
            note = self._notes.get(note_id)
            if note is None or note.deleted:
                return False
            note.deleted = True
            note.updated_at = max(note.updated_at, time.time())
            self._clear_frozen_blocks(note.project_id)
            return True

    def replace_chat_notes(
        self,
        chat_id: ChatId,
        keep_ids: set[str],
        add: list[str],
        *,
        expected_project_id: ProjectId,
        expected_watermark: float | None | Unset = UNSET,
        watermark: float | Unset = UNSET,
        retire_ids: Iterable[str] = (),
        expected_note_ids: set[str] | None = None,
    ) -> NotesSwap:
        """Swap a chat's extracted notes. See ChatStore.replace_chat_notes."""
        require_watermark_pair(expected_watermark, watermark)
        candidates = notes_to_add(add)
        retire = set(retire_ids)
        with self._lock:
            chat = self._chats.get(chat_id)
            if chat is None:
                raise KeyError(f"unknown chat: {chat_id}")
            _check_notes_write(chat, expected_project_id, expected_watermark)
            check_expected_notes(
                chat_id,
                {
                    n.id
                    for n in self._notes.values()
                    if n.chat_id == chat_id and not n.owner_edited and not n.deleted
                },
                expected_note_ids,
            )
            retired = [
                n.id
                for n in self._notes.values()
                if n.id in retire
                and retirable(n, self._chats.get(n.chat_id or ""), expected_project_id)
            ]
            for note_id in retired:
                del self._notes[note_id]
            for note_id in [
                n.id
                for n in self._notes.values()
                if n.chat_id == chat_id
                and not n.owner_edited
                and not n.deleted
                and n.id not in keep_ids
            ]:
                del self._notes[note_id]
            if not isinstance(watermark, Unset):
                chat.notes_watermark = watermark
            if not candidates:
                return NotesSwap(retired=retired)
            tombstones = [
                n.content
                for n in self._notes.values()
                if n.project_id == expected_project_id and n.deleted
            ]
            return NotesSwap(
                (
                    dataclasses.replace(self._insert_note(expected_project_id, chat_id, content))
                    for content in drop_tombstoned(candidates, tombstones)
                ),
                retired,
            )

    def delete_chat_notes(self, chat_id: ChatId) -> None:
        """Remove a chat's live notes and reset its watermark. See ChatStore.delete_chat_notes."""
        with self._lock:
            chat = self._chats.get(chat_id)
            if chat is None:
                raise KeyError(f"unknown chat: {chat_id}")
            if _feeds_notes(chat, lambda: self._has_live_notes(chat_id)):
                self._drop_chat_notes(chat, "live")
            else:
                self._delete_notes_of(chat_id, "live")
            chat.notes_watermark = None

    def _has_live_notes(self, chat_id: ChatId) -> bool:
        """Whether a chat has any note that is not a tombstone. The caller holds the lock."""
        return any(n.chat_id == chat_id and not n.deleted for n in self._notes.values())

    def _delete_notes_of(self, chat_id: ChatId, drop: NotesDrop) -> None:
        """Delete a chat's notes: every row (``"all"``) or its live ones (``"live"``)."""
        for note_id in [
            n.id
            for n in self._notes.values()
            if n.chat_id == chat_id and (drop == "all" or not n.deleted)
        ]:
            del self._notes[note_id]

    def _drop_chat_notes(self, chat: Chat, drop: NotesDrop) -> None:
        """Delete a chat's notes and clear its project's frozen notes blocks."""
        self._delete_notes_of(chat.id, drop)
        if chat.project_id is not None:
            self._clear_frozen_blocks(chat.project_id)

    def _clear_frozen_blocks(self, project_id: ProjectId) -> None:
        """Clear the frozen notes block and session of every chat in a project."""
        for chat in self._chats.values():
            if chat.project_id == project_id:
                chat.notes_block = None
                chat.notes_session_at = None

    def set_tool_policy(
        self,
        tool_name: str,
        scope: ToolScope,
        scope_id: str | None,
        enabled: bool,
        confirm: ConfirmPolicy | None = None,
        updated_at: float | None = None,
    ) -> ToolPolicy:
        """Upsert a tool policy. See ChatStore.set_tool_policy."""
        validate_tool_policy(scope, scope_id, confirm)
        policy = ToolPolicy(
            tool_name=tool_name,
            scope=scope,
            scope_id=scope_id,
            enabled=enabled,
            confirm=confirm,
            updated_at=updated_at if updated_at is not None else time.time(),
        )
        with self._lock:
            self._tool_policies[(tool_name, scope, scope_id)] = policy
        return dataclasses.replace(policy)

    def get_tool_policy(
        self, tool_name: str, scope: ToolScope, scope_id: str | None
    ) -> ToolPolicy | None:
        """Fetch a tool policy by scope key. See ChatStore.get_tool_policy."""
        with self._lock:
            policy = self._tool_policies.get((tool_name, scope, scope_id))
            return dataclasses.replace(policy) if policy is not None else None

    def delete_tool_policy(self, tool_name: str, scope: ToolScope, scope_id: str | None) -> bool:
        """Remove a tool policy row. See ChatStore.delete_tool_policy."""
        with self._lock:
            return self._tool_policies.pop((tool_name, scope, scope_id), None) is not None

    def list_tool_policies(self) -> list[ToolPolicy]:
        """List every tool policy. See ChatStore.list_tool_policies."""
        with self._lock:
            return sorted(
                (dataclasses.replace(p) for p in self._tool_policies.values()),
                key=lambda p: (p.tool_name, p.scope, p.scope_id or ""),
            )

    def resolve_tool_enablement(
        self,
        *,
        project_id: ProjectId | None = None,
        chat_id: ChatId | None = None,
    ) -> dict[str, bool]:
        """Resolve effective enablement. See ChatStore.resolve_tool_enablement."""
        with self._lock:
            if project_id is None and chat_id is not None:
                chat = self._chats.get(chat_id)
                project_id = chat.project_id if chat is not None else None
            policies = list(self._tool_policies.values())
        return resolve_enablement(policies, project_id=project_id, chat_id=chat_id)

    def resolve_tool_policy(
        self,
        *,
        project_id: ProjectId | None = None,
        chat_id: ChatId | None = None,
    ) -> ResolvedToolPolicy:
        """Read per-scope policy rows. See ChatStore.resolve_tool_policy."""
        with self._lock:
            if project_id is None and chat_id is not None:
                chat = self._chats.get(chat_id)
                project_id = chat.project_id if chat is not None else None
            policies = list(self._tool_policies.values())
        return split_policies(policies, project_id=project_id, chat_id=chat_id)

    def save_peer_caps(self, peer_id: str, caps: PeerCaps) -> None:
        """Keep the peer's newest report. See ChatStore.save_peer_caps."""
        with self._lock:
            self._peer_caps[peer_id] = caps

    def load_peer_caps(self) -> dict[str, PeerCaps]:
        """Read every saved report. See ChatStore.load_peer_caps."""
        with self._lock:
            return dict(self._peer_caps)

    def read_canary(self) -> str | None:
        """Read the canary envelope. See ChatStore.read_canary."""
        with self._lock:
            return self._canary

    def write_canary(self, envelope: str) -> bool:
        """Insert the canary if absent. See ChatStore.write_canary."""
        with self._lock:
            if self._canary is not None:
                return False
            self._canary = envelope
            return True

    def replace_canary(self, envelope: str) -> None:
        """Overwrite the canary. See ChatStore.replace_canary."""
        with self._lock:
            self._canary = envelope

    def replace_canary_if(self, expected: str, envelope: str) -> bool:
        """Swap the canary if it still matches. See ChatStore.replace_canary_if."""
        with self._lock:
            if self._canary != expected:
                return False
            self._canary = envelope
            return True

    def rotate_sealed(
        self,
        old_key: bytes,
        new_key: bytes,
        *,
        before_commit: Callable[[], None] | None = None,
    ) -> dict[str, int]:
        """Reseal the canary; nothing else is sealed here. See ChatStore.rotate_sealed."""
        with self._lock:
            replacement = key_rotation.reseal_canary(self._canary, old_key, new_key)
            if before_commit is not None:
                before_commit()
            self._canary = replacement
        return {}

    def sealed_samples(self) -> list[str]:
        """Hold nothing sealed: this backend keeps plaintext. See ChatStore.sealed_samples."""
        return []


def _copy_activity(message: Message) -> list[dict[str, object]] | None:
    """Return a private copy of a message's activity list, so no caller shares it."""
    return copy.deepcopy(message.activity)


def _chat_copy(chat: Chat) -> Chat:
    """Copy a stored chat for a caller, leaving out its frozen notes block.

    Only :meth:`ChatStore.get_chat` reads the block, the same on every backend.

    Arguments:
        chat: The stored chat.

    Returns:
        A copy with ``notes_block`` None. It shares the message list, which only
        this backend keeps on a chat.
    """
    return dataclasses.replace(chat, notes_block=None)
