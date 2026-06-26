"""Chat and project store interface.

This module defines the abstract contract for persisting chats, projects,
and messages, plus a simple in-memory implementation used for local
development and tests. A production deployment can swap in a database-backed
implementation without changing call sites.
"""

from __future__ import annotations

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
        role: The author role, for example "user", "assistant", or "system".
        content: The textual content of the message.
        created_at: Unix timestamp (seconds) when the message was recorded.
    """

    role: str
    content: str
    created_at: float = field(default_factory=time.time)


@dataclass(slots=True)
class Chat:
    """A chat thread belonging to a project.

    Arguments:
        id: Unique chat identifier.
        project_id: Identifier of the owning project.
        messages: Ordered list of messages in the chat.
    """

    id: ChatId
    project_id: ProjectId
    messages: list[Message] = field(default_factory=list)


@dataclass(slots=True)
class Project:
    """A project that groups related chats.

    Arguments:
        id: Unique project identifier.
        name: Human-readable project name.
    """

    id: ProjectId
    name: str


class ChatStore(ABC):
    """Abstract interface for chat and project persistence."""

    @abstractmethod
    def create_project(self, name: str) -> Project:
        """Create and persist a new project.

        Arguments:
            name: Human-readable project name.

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
    def create_chat(self, project_id: ProjectId) -> Chat:
        """Create and persist a new chat within a project.

        Arguments:
            project_id: Identifier of the owning project.

        Returns:
            The newly created chat.

        Raises:
            KeyError: If the project does not exist.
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
    def append_message(self, chat_id: ChatId, message: Message) -> Chat:
        """Append a message to an existing chat.

        Arguments:
            chat_id: Identifier of the target chat.
            message: The message to append.

        Returns:
            The updated chat.

        Raises:
            KeyError: If the chat does not exist.
        """


class InMemoryChatStore(ChatStore):
    """In-memory implementation of ChatStore for development and tests."""

    def __init__(self) -> None:
        """Initialize empty project and chat tables."""
        self._projects: dict[ProjectId, Project] = {}
        self._chats: dict[ChatId, Chat] = {}

    def create_project(self, name: str) -> Project:
        """Create and persist a new project. See ChatStore.create_project."""
        project = Project(id=str(uuid.uuid4()), name=name)
        self._projects[project.id] = project
        return project

    def get_project(self, project_id: ProjectId) -> Project | None:
        """Fetch a project by identifier. See ChatStore.get_project."""
        return self._projects.get(project_id)

    def create_chat(self, project_id: ProjectId) -> Chat:
        """Create and persist a new chat. See ChatStore.create_chat."""
        if project_id not in self._projects:
            raise KeyError(f"unknown project: {project_id}")
        chat = Chat(id=str(uuid.uuid4()), project_id=project_id)
        self._chats[chat.id] = chat
        return chat

    def get_chat(self, chat_id: ChatId) -> Chat | None:
        """Fetch a chat by identifier. See ChatStore.get_chat."""
        return self._chats.get(chat_id)

    def append_message(self, chat_id: ChatId, message: Message) -> Chat:
        """Append a message to a chat. See ChatStore.append_message."""
        chat = self._chats.get(chat_id)
        if chat is None:
            raise KeyError(f"unknown chat: {chat_id}")
        chat.messages.append(message)
        return chat
