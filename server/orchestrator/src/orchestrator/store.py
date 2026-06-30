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
from dataclasses import dataclass, field

# Type aliases for the identifiers used throughout the store.
type ProjectId = str
type ChatId = str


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

    Arguments:
        id: Unique project identifier.
        name: Human-readable project name.
        instructions: Project-level system instructions, or None.
        tool_overrides: Per-project tool enable/disable overrides, by tool id.
        created_at: Unix timestamp (seconds) when the project was created.
    """

    id: ProjectId
    name: str
    instructions: str | None = None
    tool_overrides: dict[str, bool] = field(default_factory=dict)
    created_at: float = field(default_factory=time.time)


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

    # --- Projects ----------------------------------------------------------

    @abstractmethod
    def create_project(
        self,
        name: str,
        instructions: str | None = None,
        tool_overrides: dict[str, bool] | None = None,
    ) -> Project:
        """Create and persist a new project.

        Arguments:
            name: Human-readable project name.
            instructions: Optional project-level system instructions.
            tool_overrides: Optional per-project tool overrides; defaults to {}.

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
        """Initialize empty project and chat tables."""
        self._projects: dict[ProjectId, Project] = {}
        self._chats: dict[ChatId, Chat] = {}

    def create_project(
        self,
        name: str,
        instructions: str | None = None,
        tool_overrides: dict[str, bool] | None = None,
    ) -> Project:
        """Create and persist a new project. See ChatStore.create_project."""
        project = Project(
            id=str(uuid.uuid4()),
            name=name,
            instructions=instructions,
            tool_overrides=dict(tool_overrides or {}),
        )
        self._projects[project.id] = project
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
