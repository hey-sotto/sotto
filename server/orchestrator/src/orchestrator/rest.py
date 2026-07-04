# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""REST handlers for projects, chats, and messages (data-and-rest.md section 4).

This is the management surface the phone and mac-app call to list and create
conversations, separate from the OpenAI-compatible completion surface. The
handlers depend only on the :class:`~orchestrator.store.ChatStore` contract; they
never touch SQL or the in-memory dicts directly.

Errors use the api.md OpenAI envelope, not the ``{"detail": ...}`` shape sketched
in data-and-rest.md section 4.8: the app installs a global handler
(:func:`orchestrator.errors.install_error_handlers`) that rewraps every error into
``{"error": {...}}``, so that single system-wide envelope is what these endpoints
return too. The status codes match the contract: 404 for an unknown project or
chat, 400 for a bad cursor or limit, 422 for a body that fails schema validation.
"""

from __future__ import annotations

from fastapi import APIRouter, Query

from orchestrator.errors import APIError
from orchestrator.memory_policy import MemoryOverrideError, MemoryOverrides
from orchestrator.schemas import (
    ChatCreate,
    ChatOut,
    MessageOut,
    Page,
    ProjectCreate,
    ProjectOut,
)
from orchestrator.store import (
    UNSET,
    Chat,
    ChatStore,
    Message,
    Project,
)
from orchestrator.store import (
    Page as StorePage,
)

router = APIRouter(prefix="/v1", tags=["projects", "chats", "messages"])

# The literal project_id filter value selecting only project-less chats
# (data-and-rest.md section 4.5).
_PROJECT_LESS = "none"


def get_store() -> ChatStore:
    """Provide the process-wide store.

    Resolved lazily from :mod:`orchestrator.main` so this module does not import
    the app at load time (which would be circular) and so a test that swaps
    ``orchestrator.main.store`` is honored on the next request.

    Returns:
        The active ChatStore.
    """
    from orchestrator import main

    return main.store


def _validate_limit(limit: int) -> None:
    """Reject an out-of-range page limit with 400 (data-and-rest.md 4.8).

    Arguments:
        limit: The requested page size.

    Raises:
        APIError: 400 ``invalid_limit`` when outside 1..200.
    """
    if not 1 <= limit <= 200:
        raise APIError(
            status_code=400,
            message="limit must be between 1 and 200",
            type_="invalid_request_error",
            param="limit",
            code="invalid_limit",
        )


def _not_found(exc: KeyError, *, param: str) -> APIError:
    """Translate a store ``KeyError`` into a 404 in the error envelope.

    The store raises ``KeyError`` with the contract message (``unknown project:
    <id>`` / ``unknown chat: <id>``), carried through verbatim from
    ``exc.args[0]`` rather than parsing ``str(exc)``'s repr.

    Arguments:
        exc: The KeyError raised by the store.
        param: The offending field for the envelope (``project_id`` or ``chat_id``).

    Returns:
        The corresponding 404 APIError.
    """
    return APIError(
        status_code=404,
        message=str(exc.args[0]),
        type_="not_found",
        param=param,
        code="not_found",
    )


def _bad_cursor(exc: ValueError) -> APIError:
    """Translate a cursor decode failure into a 400 in the error envelope.

    Arguments:
        exc: The ValueError raised while decoding the cursor.

    Returns:
        The corresponding 400 APIError.
    """
    return APIError(
        status_code=400,
        message=str(exc),
        type_="invalid_request_error",
        param="cursor",
        code="invalid_cursor",
    )


def _memory_overrides(raw: dict[str, object] | None) -> MemoryOverrides:
    """Build validated memory overrides from a create payload, or the default.

    The domain type validates knob names and value ranges (memory.md section 5),
    so a bad payload surfaces as a 422 rather than a 500 from a later comparison.

    Arguments:
        raw: The request's ``memory_overrides`` blob, or None when absent.

    Returns:
        The validated overrides, empty (inherit everything) when absent.

    Raises:
        APIError: 422 ``<knob>_type`` / ``<knob>_out_of_range`` on an invalid knob.
    """
    try:
        return MemoryOverrides.from_dict(raw or {})
    except MemoryOverrideError as exc:
        raise APIError(
            status_code=422,
            message=str(exc),
            type_="invalid_request_error",
            param="memory_overrides",
            code=exc.code,
        ) from exc


def _project_out(project: Project) -> ProjectOut:
    """Render a stored project as its response model."""
    return ProjectOut(
        id=project.id,
        name=project.name,
        instructions=project.instructions,
        tool_overrides=project.tool_overrides,
        memory_overrides=project.memory_overrides.to_dict(),
        created_at=project.created_at,
    )


def _chat_out(chat: Chat) -> ChatOut:
    """Render a stored chat as its response model, dropping messages."""
    return ChatOut(
        id=chat.id,
        project_id=chat.project_id,
        title=chat.title,
        created_at=chat.created_at,
    )


def _message_out(message: Message) -> MessageOut:
    """Render a stored message as its response model."""
    return MessageOut(
        id=message.id,
        chat_id=message.chat_id,
        role=message.role,
        content=message.content,
        created_at=message.created_at,
    )


def _page[StoreT, OutT](page: StorePage[StoreT], render: object) -> Page[OutT]:
    """Render a store page envelope into the response page envelope.

    Arguments:
        page: The store page (items plus opaque next_cursor).
        render: Callable mapping one stored item to its response model.

    Returns:
        The response Page with rendered items and the same cursor.
    """
    return Page(items=[render(item) for item in page.items], next_cursor=page.next_cursor)


# --- Projects --------------------------------------------------------------


@router.post("/projects", status_code=201)
def create_project(body: ProjectCreate) -> ProjectOut:
    """Create a project (data-and-rest.md section 4.1).

    Arguments:
        body: The validated create payload.

    Returns:
        The created project.

    Raises:
        APIError: 422 when ``memory_overrides`` carries an unknown-typed or
            out-of-range knob (memory.md section 5).
    """
    memory_overrides = _memory_overrides(body.memory_overrides)
    project = get_store().create_project(
        name=body.name,
        instructions=body.instructions,
        tool_overrides=body.tool_overrides,
        memory_overrides=memory_overrides,
    )
    return _project_out(project)


@router.get("/projects")
def list_projects(
    limit: int = Query(default=50),
    cursor: str | None = Query(default=None),
) -> Page[ProjectOut]:
    """List projects, most recent first (data-and-rest.md section 4.2).

    Arguments:
        limit: Page size, 1..200.
        cursor: Opaque cursor from a previous page, or None for the first.

    Returns:
        A page of projects.

    Raises:
        APIError: 400 for a bad limit or cursor.
    """
    _validate_limit(limit)
    try:
        page = get_store().list_projects(limit=limit, cursor=cursor)
    except ValueError as exc:
        raise _bad_cursor(exc) from exc
    return _page(page, _project_out)


@router.get("/projects/{project_id}")
def get_project(project_id: str) -> ProjectOut:
    """Get one project (data-and-rest.md section 4.3).

    Arguments:
        project_id: The project id from the path.

    Returns:
        The project.

    Raises:
        APIError: 404 when no such project exists.
    """
    project = get_store().get_project(project_id)
    if project is None:
        raise APIError(
            status_code=404,
            message=f"unknown project: {project_id}",
            type_="not_found",
            param="project_id",
            code="not_found",
        )
    return _project_out(project)


# --- Chats -----------------------------------------------------------------


@router.post("/chats", status_code=201)
def create_chat(body: ChatCreate) -> ChatOut:
    """Create a chat, optionally within a project (data-and-rest.md section 4.4).

    Arguments:
        body: The validated create payload.

    Returns:
        The created chat.

    Raises:
        APIError: 404 when a given project_id does not exist.
    """
    try:
        chat = get_store().create_chat(project_id=body.project_id, title=body.title)
    except KeyError as exc:
        raise _not_found(exc, param="project_id") from exc
    return _chat_out(chat)


@router.get("/chats")
def list_chats(
    project_id: str | None = Query(default=None),
    limit: int = Query(default=50),
    cursor: str | None = Query(default=None),
) -> Page[ChatOut]:
    """List chats, most recent first, optionally filtered (data-and-rest.md 4.5).

    Arguments:
        project_id: Absent for all chats, the literal ``none`` for project-less
            chats only, or a project id to scope to that project.
        limit: Page size, 1..200.
        cursor: Opaque cursor from a previous page, or None for the first.

    Returns:
        A page of chats.

    Raises:
        APIError: 400 for a bad limit or cursor.
    """
    _validate_limit(limit)
    # An absent OR empty project_id returns all chats; the literal "none" scopes to
    # project-less chats; any other value scopes to that project. A present-but-empty
    # query param is treated as absent, otherwise it would filter on "" and return
    # nothing (data-and-rest.md 4.5: filter applies "when present and non-empty").
    if not project_id:
        project_filter: str | None | object = UNSET
    elif project_id == _PROJECT_LESS:
        project_filter = None
    else:
        project_filter = project_id
    try:
        page = get_store().list_chats(project_filter, limit=limit, cursor=cursor)
    except ValueError as exc:
        raise _bad_cursor(exc) from exc
    return _page(page, _chat_out)


@router.get("/chats/{chat_id}")
def get_chat(chat_id: str) -> ChatOut:
    """Get one chat's metadata (data-and-rest.md section 4.6).

    Arguments:
        chat_id: The chat id from the path.

    Returns:
        The chat metadata, without messages.

    Raises:
        APIError: 404 when no such chat exists.
    """
    chat = get_store().get_chat(chat_id)
    if chat is None:
        raise APIError(
            status_code=404,
            message=f"unknown chat: {chat_id}",
            type_="not_found",
            param="chat_id",
            code="not_found",
        )
    return _chat_out(chat)


@router.get("/chats/{chat_id}/messages")
def list_messages(
    chat_id: str,
    limit: int = Query(default=50),
    cursor: str | None = Query(default=None),
) -> Page[MessageOut]:
    """List a chat's messages chronologically (data-and-rest.md section 4.7).

    Arguments:
        chat_id: The chat id from the path.
        limit: Page size, 1..200.
        cursor: Opaque cursor from a previous page, or None for the first.

    Returns:
        A page of messages, oldest first.

    Raises:
        APIError: 404 when the chat does not exist, 400 for a bad limit or cursor.
    """
    _validate_limit(limit)
    try:
        page = get_store().list_messages(chat_id, limit=limit, cursor=cursor)
    except KeyError as exc:
        raise _not_found(exc, param="chat_id") from exc
    except ValueError as exc:
        raise _bad_cursor(exc) from exc
    return _page(page, _message_out)
