# SPDX-License-Identifier: AGPL-3.0-or-later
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
import json
import time
import uuid
from abc import ABC, abstractmethod
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from typing import Literal

from orchestrator.memory_policy import MemoryOverrides

# Type aliases for the identifiers used throughout the store.
type ProjectId = str
type ChatId = str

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


@dataclass(slots=True)
class Message:
    """A single chat message.

    Arguments:
        role: The author role, one of "system", "user", "assistant", or "tool".
        content: The textual content of the message. May be empty, never null.
        id: Unique message identifier, assigned by the store on append.
        chat_id: Identifier of the owning chat, set by the store on append.
        created_at: Unix timestamp (seconds) when the message was recorded.
    """

    role: str
    content: str
    id: str = ""
    chat_id: ChatId = ""
    created_at: float = field(default_factory=time.time)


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
        messages: Ordered messages, used only by the in-memory backend.
    """

    id: ChatId
    project_id: ProjectId | None = None
    title: str | None = None
    created_at: float = field(default_factory=time.time)
    messages: list[Message] = field(default_factory=list, compare=False)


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


class _Unset:
    """Sentinel type distinguishing an omitted filter from an explicit None."""

    __slots__ = ()

    def __repr__(self) -> str:
        """Return a stable, readable representation for the sentinel."""
        return "UNSET"


# Singleton sentinel: ``list_chats(UNSET)`` means "no project filter" whereas
# ``list_chats(None)`` means "only chats with no project".
UNSET = _Unset()


def encode_cursor(created_at: float, item_id: str) -> str:
    """Encode an opaque pagination cursor from an item's sort key.

    The cursor is the base64url of a small JSON object holding the last item's
    ``(created_at, id)`` pair, so every backend mints identical cursors and a
    cursor is meaningless to clients beyond passing it back unchanged.

    Arguments:
        created_at: The item's Unix timestamp.
        item_id: The item's identifier.

    Returns:
        A URL-safe base64 cursor string.
    """
    payload = json.dumps({"t": created_at, "id": item_id}, separators=(",", ":"))
    return base64.urlsafe_b64encode(payload.encode("utf-8")).decode("ascii")


def decode_cursor(cursor: str) -> tuple[float, str]:
    """Decode an opaque pagination cursor back into its sort key.

    Arguments:
        cursor: A cursor previously produced by :func:`encode_cursor`.

    Returns:
        The decoded ``(created_at, id)`` pair.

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
        name: str | _Unset = UNSET,
        instructions: str | None | _Unset = UNSET,
        tool_overrides: dict[str, bool] | _Unset = UNSET,
        memory_overrides: MemoryOverrides | _Unset = UNSET,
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
        chat-scoped tool policies), and the project-scoped tool policies. This is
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
    ) -> Chat:
        """Create and persist a new chat, optionally within a project.

        Arguments:
            project_id: Owning project, or None for a project-less chat.
            title: Optional chat title.

        Returns:
            The newly created chat.

        Raises:
            KeyError: If project_id is given and does not exist.
        """

    @abstractmethod
    def get_chat(self, chat_id: ChatId) -> Chat | None:
        """Fetch a chat by identifier.

        Arguments:
            chat_id: Identifier of the chat to fetch.

        Returns:
            The chat, or None if it does not exist.
        """

    @abstractmethod
    def list_chats(
        self,
        project_id: ProjectId | None | _Unset = UNSET,
        limit: int = 50,
        cursor: str | None = None,
    ) -> Page[Chat]:
        """List chats, most recent first, with an optional project filter.

        Arguments:
            project_id: UNSET for all chats, None for project-less chats only, or
                a project id to scope to that project.
            limit: Maximum number of chats to return.
            cursor: Opaque cursor from a previous page, or None for the first.

        Returns:
            A page of chats ordered by created_at then id, both descending.
        """

    @abstractmethod
    def delete_chat(self, chat_id: ChatId) -> None:
        """Delete a chat, its messages, and its chat-scoped tool policies.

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
    def append_message(self, chat_id: ChatId, message: Message) -> Message:
        """Append a message to an existing chat.

        Assigns ``id`` (if unset) and ``chat_id``, persists the message, and
        returns the stored object.

        Arguments:
            chat_id: Identifier of the target chat.
            message: The message to append.

        Returns:
            The stored message, with id and chat_id populated.

        Raises:
            KeyError: If the chat does not exist.
        """

    @abstractmethod
    def list_messages(
        self, chat_id: ChatId, limit: int = 50, cursor: str | None = None
    ) -> Page[Message]:
        """List a chat's messages in chronological order.

        Arguments:
            chat_id: Identifier of the chat whose messages to list.
            limit: Maximum number of messages to return.
            cursor: Opaque cursor from a previous page, or None for the first.

        Returns:
            A page of messages ordered by created_at then id, both ascending.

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
        key: Callable mapping a row to its ``(created_at, id)`` sort key.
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
        last_created_at, last_id = key(window[-1])  # type: ignore[operator]
        next_cursor = encode_cursor(last_created_at, last_id)
    return Page(items=window, next_cursor=next_cursor)


class InMemoryChatStore(ChatStore):
    """In-memory implementation of ChatStore for development and tests."""

    def __init__(self) -> None:
        """Initialize empty project, chat, and tool-policy tables."""
        self._projects: dict[ProjectId, Project] = {}
        self._chats: dict[ChatId, Chat] = {}
        self._tool_policies: dict[tuple[str, str, str | None], ToolPolicy] = {}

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
        self._projects[project.id] = project
        self._replace_project_overrides(project.id, tool_overrides or {})
        return project

    def get_project(self, project_id: ProjectId) -> Project | None:
        """Fetch a project by identifier. See ChatStore.get_project."""
        return self._projects.get(project_id)

    def list_projects(self, limit: int = 50, cursor: str | None = None) -> Page[Project]:
        """List projects, most recent first. See ChatStore.list_projects."""
        rows = sorted(
            self._projects.values(),
            key=lambda p: (p.created_at, p.id),
            reverse=True,
        )
        return _paginate(rows, lambda p: (p.created_at, p.id), limit, cursor, descending=True)

    def update_project(
        self,
        project_id: ProjectId,
        name: str | _Unset = UNSET,
        instructions: str | None | _Unset = UNSET,
        tool_overrides: dict[str, bool] | _Unset = UNSET,
        memory_overrides: MemoryOverrides | _Unset = UNSET,
    ) -> Project:
        """Update a project's mutable fields. See ChatStore.update_project."""
        project = self._projects.get(project_id)
        if project is None:
            raise KeyError(f"unknown project: {project_id}")
        if not isinstance(name, _Unset):
            project.name = name
        if not isinstance(instructions, _Unset):
            project.instructions = instructions
        if not isinstance(tool_overrides, _Unset):
            self._replace_project_overrides(project_id, tool_overrides)
        if not isinstance(memory_overrides, _Unset):
            project.memory_overrides = memory_overrides
        return project

    def project_tool_overrides(self, project_id: ProjectId) -> dict[str, bool]:
        """Derive the override map from project-scope rows. See ChatStore."""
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
        for policy in self._tool_policies.values():
            if policy.scope == "project" and policy.scope_id in wanted:
                out[policy.scope_id][policy.tool_name] = policy.enabled
        return out

    def _replace_project_overrides(self, project_id: ProjectId, overrides: dict[str, bool]) -> None:
        """Make the project's policy rows exactly ``overrides`` (a replacement).

        A kept tool keeps its row's ``confirm`` override; a tool missing from the
        map has its row deleted, which means inherit.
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
        if project_id not in self._projects:
            raise KeyError(f"unknown project: {project_id}")
        del self._projects[project_id]
        # Reuse delete_chat so the per-chat cascade (messages, chat-scoped policies)
        # is defined once and cannot drift from the single-chat path.
        for chat_id in [c.id for c in self._chats.values() if c.project_id == project_id]:
            self.delete_chat(chat_id)
        for key in [k for k in self._tool_policies if k[1] == "project" and k[2] == project_id]:
            del self._tool_policies[key]

    def create_chat(
        self,
        project_id: ProjectId | None = None,
        title: str | None = None,
    ) -> Chat:
        """Create and persist a new chat. See ChatStore.create_chat."""
        if project_id is not None and project_id not in self._projects:
            raise KeyError(f"unknown project: {project_id}")
        chat = Chat(id=str(uuid.uuid4()), project_id=project_id, title=title)
        self._chats[chat.id] = chat
        return chat

    def get_chat(self, chat_id: ChatId) -> Chat | None:
        """Fetch a chat by identifier. See ChatStore.get_chat."""
        return self._chats.get(chat_id)

    def list_chats(
        self,
        project_id: ProjectId | None | _Unset = UNSET,
        limit: int = 50,
        cursor: str | None = None,
    ) -> Page[Chat]:
        """List chats, most recent first. See ChatStore.list_chats."""
        chats = list(self._chats.values())
        if not isinstance(project_id, _Unset):
            chats = [c for c in chats if c.project_id == project_id]
        rows = sorted(chats, key=lambda c: (c.created_at, c.id), reverse=True)
        return _paginate(rows, lambda c: (c.created_at, c.id), limit, cursor, descending=True)

    def delete_chat(self, chat_id: ChatId) -> None:
        """Delete a chat and everything scoped to it. See ChatStore.delete_chat."""
        if chat_id not in self._chats:
            raise KeyError(f"unknown chat: {chat_id}")
        # The chat owns its messages inline, so dropping it removes them too.
        del self._chats[chat_id]
        for key in [k for k in self._tool_policies if k[1] == "chat" and k[2] == chat_id]:
            del self._tool_policies[key]

    def rename_chat(self, chat_id: ChatId, title: str | None) -> Chat:
        """Set a chat's title. See ChatStore.rename_chat."""
        chat = self._chats.get(chat_id)
        if chat is None:
            raise KeyError(f"unknown chat: {chat_id}")
        chat.title = title
        return chat

    def replace_chat_title(self, chat_id: ChatId, expected: str | None, title: str) -> bool:
        """Swap a chat's title if unchanged. See ChatStore.replace_chat_title."""
        chat = self._chats.get(chat_id)
        if chat is None or chat.title != expected:
            return False
        chat.title = title
        return True

    def append_message(self, chat_id: ChatId, message: Message) -> Message:
        """Append a message to a chat. See ChatStore.append_message."""
        chat = self._chats.get(chat_id)
        if chat is None:
            raise KeyError(f"unknown chat: {chat_id}")
        if not message.id:
            message.id = str(uuid.uuid4())
        message.chat_id = chat_id
        chat.messages.append(message)
        return message

    def list_messages(
        self, chat_id: ChatId, limit: int = 50, cursor: str | None = None
    ) -> Page[Message]:
        """List a chat's messages chronologically. See ChatStore.list_messages."""
        chat = self._chats.get(chat_id)
        if chat is None:
            raise KeyError(f"unknown chat: {chat_id}")
        rows = sorted(chat.messages, key=lambda m: (m.created_at, m.id))
        return _paginate(rows, lambda m: (m.created_at, m.id), limit, cursor, descending=False)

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
        self._tool_policies[(tool_name, scope, scope_id)] = policy
        return policy

    def get_tool_policy(
        self, tool_name: str, scope: ToolScope, scope_id: str | None
    ) -> ToolPolicy | None:
        """Fetch a tool policy by scope key. See ChatStore.get_tool_policy."""
        return self._tool_policies.get((tool_name, scope, scope_id))

    def delete_tool_policy(self, tool_name: str, scope: ToolScope, scope_id: str | None) -> bool:
        """Remove a tool policy row. See ChatStore.delete_tool_policy."""
        return self._tool_policies.pop((tool_name, scope, scope_id), None) is not None

    def list_tool_policies(self) -> list[ToolPolicy]:
        """List every tool policy. See ChatStore.list_tool_policies."""
        return sorted(
            self._tool_policies.values(),
            key=lambda p: (p.tool_name, p.scope, p.scope_id or ""),
        )

    def resolve_tool_enablement(
        self,
        *,
        project_id: ProjectId | None = None,
        chat_id: ChatId | None = None,
    ) -> dict[str, bool]:
        """Resolve effective enablement. See ChatStore.resolve_tool_enablement."""
        if project_id is None and chat_id is not None:
            chat = self._chats.get(chat_id)
            project_id = chat.project_id if chat is not None else None
        return resolve_enablement(
            self._tool_policies.values(), project_id=project_id, chat_id=chat_id
        )

    def resolve_tool_policy(
        self,
        *,
        project_id: ProjectId | None = None,
        chat_id: ChatId | None = None,
    ) -> ResolvedToolPolicy:
        """Read per-scope policy rows. See ChatStore.resolve_tool_policy."""
        if project_id is None and chat_id is not None:
            chat = self._chats.get(chat_id)
            project_id = chat.project_id if chat is not None else None
        return split_policies(self._tool_policies.values(), project_id=project_id, chat_id=chat_id)
