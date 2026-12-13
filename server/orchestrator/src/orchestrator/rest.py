# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors

"""REST handlers for projects, chats, and messages (data-and-rest.md section 4).

This is the management surface the phone and mac-app call to list and create
conversations, separate from the OpenAI-compatible completion surface. The
handlers depend only on the :class:`~orchestrator.store.ChatStore` contract; they
never touch SQL or the in-memory dicts directly.

Errors use the api.md OpenAI envelope, not the ``{"detail": ...}`` shape sketched
in data-and-rest.md section 4.10: the app installs a global handler
(:func:`orchestrator.errors.install_error_handlers`) that rewraps every error into
``{"error": {...}}``, so that single system-wide envelope is what these endpoints
return too. The status codes match the contract: 404 for an unknown project or
chat, 400 for a bad cursor or limit, 422 for a body that fails schema validation.
"""

from __future__ import annotations

import contextlib
import logging
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Literal

from fastapi import APIRouter, Query, Response, status

from orchestrator.background_work import store_call
from orchestrator.chat_titles import pending_titles
from orchestrator.config import load_tools_config
from orchestrator.errors import APIError
from orchestrator.memory_policy import MemoryOverrideError, MemoryOverrides
from orchestrator.project_notes import NOTES_TOKEN_CAP, estimate_tokens, render_notes_block
from orchestrator.schemas import (
    ActivityItemOut,
    ChatCreate,
    ChatOut,
    ChatUpdate,
    EffectiveToolPolicy,
    EffectiveToolPolicyEntry,
    MessageOut,
    NoteOut,
    NotesOut,
    NoteUpdate,
    Page,
    ProjectCreate,
    ProjectOut,
    ProjectUpdate,
    ToolCatalog,
    ToolCatalogEntry,
    ToolPolicyOut,
    ToolPolicyRowOut,
    ToolPolicySet,
)
from orchestrator.store import (
    UNSET,
    Chat,
    ChatStore,
    Message,
    Project,
    ProjectNote,
    ToolPolicy,
    Unset,
    validate_tool_policy,
)
from orchestrator.store import (
    Page as StorePage,
)
from orchestrator.sync_acceptor import store_locked
from orchestrator.sync_engine import SyncHub
from orchestrator.tool_projection import (
    KEEP_CONFIRM,
    publish_tool_toggle,
    replace_project_toggles,
    tombstone_project_toggles,
)
from orchestrator.tools import (
    TOOL_REGISTRY,
    effective_enabled,
    is_phone_tool,
    is_registered_tool,
    is_withheld,
    unavailable_reason,
)

router = APIRouter(prefix="/v1", tags=["projects", "chats", "messages"])

_logger = logging.getLogger(__name__)

# The literal project_id filter value selecting only project-less chats
# (data-and-rest.md section 4.5).
_PROJECT_LESS = "none"

SYNC_START_WAIT_S = 5.0
"""How long a Mac-side tool switch waits for the sidecar to report the Mac's id."""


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


@dataclass(frozen=True, slots=True)
class _SyncWriter:
    """Where a Mac-side tool switch is published, and the id it is stamped with."""

    hub: SyncHub
    mac_device_id: str


async def _sync_writer() -> _SyncWriter | None:
    """Resolve how a Mac-side global or project tool switch must be written.

    With no ``SOTTO_SIDECAR_SOCKET`` there is no sync acceptor and no phone to
    tell, so the caller writes ``tool_policy`` directly, as before sync existed.
    With one, the switch goes through the change log stamped with the Mac's
    endpoint id; that id comes from the sidecar's ``hello``, so this waits up to
    :data:`SYNC_START_WAIT_S` for it. Call it before writing anything, so a
    refusal leaves every store untouched.

    Returns:
        The hub and the Mac's id, or None when sync is not configured.

    Raises:
        APIError: 503 ``sync_starting`` when the id is still unknown after the
            wait, or 503 ``orchestrator_locked`` when the stores are locked (an
            encrypted store whose key has not arrived).
    """
    from orchestrator import main

    acceptor = main.sync_acceptor
    if acceptor is None:
        return None
    if store_locked():
        raise APIError(
            status_code=503,
            message="the orchestrator is locked; unlock it with the session key",
            type_="service_unavailable",
            code="orchestrator_locked",
        )
    mac_device_id = await acceptor.wait_for_device_id(SYNC_START_WAIT_S)
    if mac_device_id is None:
        raise APIError(
            status_code=503,
            message="phone sync is still starting (the sidecar has not answered); retry shortly",
            type_="service_unavailable",
            code="sync_starting",
        )
    return _SyncWriter(hub=acceptor.hub, mac_device_id=mac_device_id)


def _validate_limit(limit: int) -> None:
    """Reject an out-of-range page limit with 400 (data-and-rest.md 4.10).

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


def _unknown_tool(tool_name: str, *, param: str) -> APIError:
    """Build the 422 ``unknown_tool`` error for a name outside the live registry."""
    return APIError(
        status_code=422,
        message=f"unknown tool: {tool_name}",
        type_="invalid_request_error",
        param=param,
        code="unknown_tool",
    )


def _phone_tool_on(tool_name: str, *, param: str) -> APIError:
    """Build the 422 ``invalid_tool_policy`` error for a phone tool set on below global."""
    return APIError(
        status_code=422,
        message=(
            f"{tool_name} is a phone tool; phone tools can only be turned off "
            "per project or chat, and turned on only globally"
        ),
        type_="invalid_request_error",
        param=param,
        code="invalid_tool_policy",
    )


def _tool_overrides(raw: dict[str, bool] | None) -> dict[str, bool]:
    """Validate a request's ``tool_overrides`` before it is written as policy rows.

    Every key must be a registered tool, the same rule ``PUT /v1/tools/policy``
    applies, so a typo is refused instead of stored as a row that never matches.
    A phone tool can only be turned off per project: ``tool.invoke`` carries no
    project, so the phone vetoes against its global toggle and the resolver ignores
    a project-scope "on" for it (tools.md 4.2). Rejecting it here, rather than
    storing a row that does nothing, tells the client why.

    Arguments:
        raw: The request's ``tool_overrides`` map, or None when null or absent.

    Returns:
        The validated map, empty when absent.

    Raises:
        APIError: 422 ``unknown_tool`` when a key is not a registered tool, or 422
            ``invalid_tool_policy`` when a phone tool is set to true.
    """
    overrides = raw or {}
    for tool_name, enabled in overrides.items():
        if not is_registered_tool(tool_name):
            raise _unknown_tool(tool_name, param="tool_overrides")
        if enabled and is_phone_tool(tool_name):
            raise _phone_tool_on(tool_name, param="tool_overrides")
    return overrides


def _default_project_id() -> str | None:
    """Return the default project's id, never creating the project.

    Resolved lazily from :mod:`orchestrator.main`, like the store.

    Returns:
        The default project's id, or None when there is none yet.
    """
    from orchestrator import main

    return main.default_project_id()


def _project_out(
    project: Project,
    tool_overrides: dict[str, bool] | None = None,
    *,
    default_id: str | None | Unset = UNSET,
) -> ProjectOut:
    """Render a stored project as its response model.

    The tool overrides are derived from the project's policy rows, not stored on
    the project.

    Arguments:
        project: The stored project.
        tool_overrides: The project's override map when the caller already read it
            (a listing reads a whole page at once), else read here.
        default_id: The default project's id when the caller already resolved it
            (a listing resolves it once), else resolved here.
    """
    if tool_overrides is None:
        tool_overrides = get_store().project_tool_overrides(project.id)
    if isinstance(default_id, Unset):
        default_id = _default_project_id()
    return ProjectOut(
        id=project.id,
        name=project.name,
        instructions=project.instructions,
        tool_overrides=tool_overrides,
        memory_overrides=project.memory_overrides.to_dict(),
        created_at=project.created_at,
        is_default=project.id == default_id,
    )


def _chat_out(chat: Chat) -> ChatOut:
    """Render a stored chat as its response model, dropping messages."""
    return ChatOut(
        id=chat.id,
        project_id=chat.project_id,
        title=chat.title,
        created_at=chat.created_at,
        origin=chat.origin,
        hidden=chat.hidden,
        pinned=chat.pinned,
        shared=chat.shared,
        last_activity_at=chat.last_activity_at,
        user_turns=chat.user_turns,
    )


def _note_out(note: ProjectNote, chat_title: str | None) -> NoteOut:
    """Render a stored note as its response model.

    Arguments:
        note: The stored note.
        chat_title: The title of the chat the note came from, or None.
    """
    return NoteOut(
        id=note.id,
        project_id=note.project_id,
        chat_id=note.chat_id,
        chat_title=chat_title,
        content=note.content,
        created_at=note.created_at,
        updated_at=note.updated_at,
        owner_edited=note.owner_edited,
    )


def _message_out(message: Message) -> MessageOut:
    """Render a stored message as its response model."""
    return MessageOut(
        id=message.id,
        chat_id=message.chat_id,
        role=message.role,
        content=message.content,
        created_at=message.created_at,
        activity=(
            None
            if message.activity is None
            else [ActivityItemOut.model_validate(item) for item in message.activity]
        ),
    )


def _tool_policy_out(policy: ToolPolicy) -> ToolPolicyOut:
    """Render a stored tool policy as its response model."""
    return ToolPolicyOut(
        tool_name=policy.tool_name,
        scope=policy.scope,
        scope_id=policy.scope_id,
        enabled=policy.enabled,
        confirm=policy.confirm,
        updated_at=policy.updated_at,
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
async def create_project(body: ProjectCreate) -> ProjectOut:
    """Create a project (data-and-rest.md section 4.1).

    With phone sync configured, ``tool_overrides`` are published through the
    change log once the project exists (tools.md 4.4), rather than written as rows.
    If that publish fails, the just-created project is removed again before the
    500, so a client's retry cannot leave a duplicate.

    Arguments:
        body: The validated create payload.

    Returns:
        The created project.

    Raises:
        APIError: 422 when ``memory_overrides`` carries an unknown-typed or
            out-of-range knob (memory.md section 5), ``unknown_tool`` when
            ``tool_overrides`` names an unregistered tool, or ``invalid_tool_policy``
            when it turns a phone tool on; 503 ``sync_starting`` (nothing written)
            when it carries overrides and phone sync has not started yet, or 503
            ``orchestrator_locked`` (nothing written) when the stores are locked.
    """
    memory_overrides = _memory_overrides(body.memory_overrides)
    tool_overrides = _tool_overrides(body.tool_overrides)
    writer = await _sync_writer() if tool_overrides else None
    store = get_store()
    project = await store_call(
        store.create_project,
        name=body.name,
        instructions=body.instructions,
        tool_overrides=tool_overrides if writer is None else {},
        memory_overrides=memory_overrides,
    )
    if writer is not None:
        try:
            await replace_project_toggles(
                writer.hub,
                store,
                project_id=project.id,
                overrides=tool_overrides,
                mac_device_id=writer.mac_device_id,
            )
        except Exception:
            await _discard_created_project(writer, store, project.id)
            raise
    return await store_call(_project_out, project)


async def _discard_created_project(writer: _SyncWriter, store: ChatStore, project_id: str) -> None:
    """Remove a project whose create failed partway, tombstoning any toggle it got.

    Best effort: the create is already answering 500, so a failure here is logged
    rather than raised over the original error.

    Arguments:
        writer: Where the project's toggles were being published.
        store: The canonical chat store.
        project_id: The project the failed create made.
    """
    try:
        await tombstone_project_toggles(
            writer.hub, store, project_id=project_id, mac_device_id=writer.mac_device_id
        )
    except Exception:
        _logger.exception("could not tombstone the toggles of failed create %s", project_id)
    try:
        await store_call(store.delete_project, project_id)
    except Exception:
        _logger.exception("could not remove project %s after its create failed", project_id)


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
    # One read for the whole page, not one query per project.
    overrides = get_store().project_tool_overrides_many([p.id for p in page.items])
    default_id = _default_project_id()
    return _page(
        page, lambda project: _project_out(project, overrides[project.id], default_id=default_id)
    )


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


@router.patch("/projects/{project_id}")
async def update_project(project_id: str, body: ProjectUpdate) -> ProjectOut:
    """Update a project's mutable fields (data-and-rest.md section 4.11).

    Only the keys present in the body are forwarded to the store, read from
    ``model_fields_set`` rather than from a None default, so ``{"instructions":
    null}`` clears the instructions while an omitted key leaves them untouched.
    With phone sync configured, a ``tool_overrides`` replacement is published
    through the change log (tools.md 4.4) after the other fields are written.

    Arguments:
        project_id: The project id from the path.
        body: The validated partial update.

    Returns:
        The updated project.

    Raises:
        APIError: 404 when no such project exists, 422 when ``memory_overrides``
            carries an unknown-typed or out-of-range knob (memory.md section 5),
            ``unknown_tool`` when ``tool_overrides`` names an unregistered tool, or
            ``invalid_tool_policy`` when it turns a phone tool on; 503
            ``sync_starting`` (nothing written) when it carries ``tool_overrides``
            and phone sync has not started yet, or 503 ``orchestrator_locked``
            (nothing written) when the stores are locked. A failed toggle publish
            answers 500 after the other fields were written; a retry with the same
            body converges.
    """
    present = body.model_fields_set
    changes: dict[str, object] = {}
    if "name" in present and body.name is not None:
        changes["name"] = body.name
    if "instructions" in present:
        changes["instructions"] = body.instructions
    overrides = _tool_overrides(body.tool_overrides) if "tool_overrides" in present else None
    if "memory_overrides" in present:
        changes["memory_overrides"] = _memory_overrides(body.memory_overrides)
    writer = await _sync_writer() if overrides is not None else None
    if overrides is not None and writer is None:
        changes["tool_overrides"] = overrides
    store = get_store()
    try:
        project = await store_call(store.update_project, project_id, **changes)  # type: ignore[arg-type]
    except KeyError as exc:
        raise _not_found(exc, param="project_id") from exc
    if overrides is not None and writer is not None:
        await replace_project_toggles(
            writer.hub,
            store,
            project_id=project_id,
            overrides=overrides,
            mac_device_id=writer.mac_device_id,
        )
    return await store_call(_project_out, project)


@router.delete("/projects/{project_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_project(project_id: str) -> Response:
    """Delete a project and everything scoped to it (data-and-rest.md section 4.12).

    The chats, their messages, and the tool policies cascade inside the store. The
    project-scoped memories cascade here instead, because they live in their own
    store (memory.md section 6) that ``ChatStore`` has no handle on. Both halves are
    the cascade sync.md section 9.1 already ratifies for a replicated ``project``
    delete, so a delete made here and one replicated through the SyncEngine converge.

    The memory sweep runs after the store delete, so a 404 for an unknown project
    costs nothing and a failed store delete never orphans the project's memories.
    The two stores have no shared transaction, so the reverse window stays open: a
    memory-store fault partway through the sweep answers 500 with the project and its
    chats already gone and some of its memories left behind. That is the lesser of the
    two failures (the survivors are unreachable through project recall, since the
    project they name no longer resolves) and it is self-healing: repeating the delete
    404s, so the Memory surface is where such a leftover is cleaned up. Closing it
    properly needs a cross-store unit of work, which is out of scope here.

    With phone sync configured, every live ``tool_toggle`` record for the project
    is tombstoned in the change log first (tools.md 4.4), before the store delete
    and the memory sweep, so neither a reconcile nor the phone's mirror keeps a
    switch for a project that is gone, whichever later step fails. The tombstones
    are idempotent, so a delete that failed after them can be retried and finishes
    cleanly (the project is still there until the store delete succeeds).

    Arguments:
        project_id: The project id from the path.

    Returns:
        An empty 204 response.

    Raises:
        APIError: 404 when no such project exists, 503 ``sync_starting``
            (nothing deleted) when phone sync has not started yet, or 503
            ``orchestrator_locked`` (nothing deleted) when the stores are locked.
    """
    writer = await _sync_writer()
    store = get_store()
    if writer is not None:
        if await store_call(store.get_project, project_id) is None:
            raise _not_found(KeyError(f"unknown project: {project_id}"), param="project_id")
        await tombstone_project_toggles(
            writer.hub, store, project_id=project_id, mac_device_id=writer.mac_device_id
        )
    try:
        await store_call(store.delete_project, project_id)
    except KeyError as exc:
        raise _not_found(exc, param="project_id") from exc
    await store_call(_forget_project_memories, project_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


def _forget_project_memories(project_id: str) -> None:
    """Delete the memories scoped to a project that has just been deleted.

    Resolved lazily from :mod:`orchestrator.main`, like the chat store, so this
    module does not import the app at load time and a test that swaps
    ``orchestrator.main.memory_store`` is honored on the next request.

    When at least one memory goes and recall is on, the turn-note memo is forgotten
    too, so none of them keeps riding an open chat's earlier messages (memory.md
    section 6).

    Arguments:
        project_id: The project whose scoped memories should go.
    """
    from orchestrator import main

    store = main.memory_store
    # Filtered by project alone, not also by scope: scope and project_id are coupled
    # (memory.md section 1.2, enforced by validate_scope_coupling), so a non-null
    # project_id already implies project scope, and a global memory carries none and
    # cannot match. Passing both would only add a redundant predicate.
    removed = False
    try:
        for memory in store.list_memories(project_id=project_id):
            store.delete_memory(memory.id)
            removed = True
    finally:
        # Even a cascade that failed partway has removed memories a note may carry.
        if removed:
            main.forget_memory_notes()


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
    hidden: Literal["true", "false", "any"] | None = Query(default=None),
    limit: int = Query(default=50),
    cursor: str | None = Query(default=None),
) -> Page[ChatOut]:
    """List chats, most recently active first, optionally filtered (data-and-rest.md 4.5).

    Arguments:
        project_id: Absent for all chats, the literal ``none`` for project-less
            chats only, or a project id to scope to that project.
        hidden: Absent or ``false`` for the chat list without hidden voice chats,
            ``true`` for hidden voice chats only, or ``any`` for both. Leaving
            them out by default keeps a client that predates voice chats from
            listing every voice command.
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
    hidden_filter: bool | Unset = UNSET if hidden == "any" else hidden == "true"
    try:
        page = get_store().list_chats(
            project_filter, hidden=hidden_filter, limit=limit, cursor=cursor
        )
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
        raise _unknown_chat(chat_id)
    return _chat_out(chat)


def _unknown_chat(chat_id: str) -> APIError:
    """Build the 404 for a chat that does not exist.

    Arguments:
        chat_id: The chat id that was not found.

    Returns:
        The 404 APIError naming ``chat_id``.
    """
    return _not_found(KeyError(f"unknown chat: {chat_id}"), param="chat_id")


def _move_target(project_id: str | None) -> str:
    """Resolve where a PATCH that names ``project_id`` moves a chat.

    Null means "out of its project", the same as naming the default project: the
    chat lands in the default project rather than in no project, because a turn
    resolves a chat under its project and a project-less chat could not take one.

    Arguments:
        project_id: The ``project_id`` the body named, or None.

    Returns:
        The project id to move the chat to.
    """
    if project_id is not None:
        return project_id
    from orchestrator import main

    return main.default_project().id


@router.patch("/chats/{chat_id}")
def update_chat(chat_id: str, body: ChatUpdate) -> ChatOut:
    """Rename, pin, keep, share, or move a chat (data-and-rest.md section 4.8).

    Only the keys present in the body change, read from ``model_fields_set``, so an
    empty body changes nothing and returns the chat as it is. The
    flags and the move are written in one store call, so a concurrent PATCH never
    interleaves with them; a title in the same body is a second write.

    Arguments:
        chat_id: The chat id from the path.
        body: The validated partial update.

    Returns:
        The updated chat metadata.

    Raises:
        APIError: 404 when no such chat or no such target project exists, 409
            ``chat_not_in_project`` when ``shared: true`` names a chat that is
            not, or will not be, in a project other than the default one.
    """
    present = body.model_fields_set
    store = get_store()
    # A flag is never null once validated, so None means the key was absent.
    pinned: bool | Unset = UNSET if body.pinned is None else body.pinned
    hidden: bool | Unset = UNSET if body.hidden is None else body.hidden
    shared: bool | Unset = UNSET if body.shared is None else body.shared
    target: str | Unset = UNSET
    if "project_id" in present:
        # A move out resolves the default project, creating it on a fresh store, so
        # an unknown chat is refused first rather than leaving a project behind.
        if store.get_chat(chat_id) is None:
            raise _unknown_chat(chat_id)
        target = _move_target(body.project_id)
    chat: Chat | None = None
    if present - {"title"}:
        # Making a chat private or moving it drops its notes from its project.
        before = store.get_chat(chat_id) if shared is False or target is not UNSET else None
        with _warm_if_notes_change(store, before):
            try:
                chat = store.update_chat(
                    chat_id,
                    pinned=pinned,
                    hidden=hidden,
                    shared=shared,
                    project_id=target,
                    # The store refuses a share outside a real project inside its
                    # locked transaction (ChatNotInProject, answered 409 app-wide).
                    # Only a share needs the default project, so others skip the
                    # lookup.
                    default_project_id=_default_project_id() if shared is True else UNSET,
                )
            except KeyError as exc:
                raise _not_found(exc, param="project_id") from exc
        if chat is None:
            raise _unknown_chat(chat_id)
    if "title" in present:
        # A rename (a clear included) always beats the auto-title pending on a new
        # chat, even one to exactly the stand-in's words, which the stored title
        # cannot show (#396). The write and the mark are one step against the title
        # write.
        with pending_titles.writing():
            try:
                chat = store.rename_chat(chat_id, body.title)
            except KeyError as exc:
                raise _not_found(exc, param="chat_id") from exc
            pending_titles.mark_renamed(chat_id)
    if chat is None:
        # An empty body is a no-op, like the same body on PATCH /v1/projects/{id}.
        chat = store.get_chat(chat_id)
        if chat is None:
            raise _unknown_chat(chat_id)
    return _chat_out(chat)


@router.post("/chats/{chat_id}/warm", status_code=status.HTTP_202_ACCEPTED)
def warm_chat(chat_id: str) -> Response:
    """Ask the Mac to warm the prompt a chat's next turn will use (section 4.16).

    A client calls it when the owner opens a chat, so the first turn does not pay
    for a cold prompt read. It answers at once. The warm runs on the background
    model work queue, so it never delays a live turn: it sends the system message
    the chat's next turn will use (its frozen notes block while its notes session
    is open, else the project's current notes, freezing nothing), keyed by that
    message's hash so chats with one prompt share one warm (agent-loop.md 7.5). A
    chat in no project, which cannot take a turn, warms nothing.

    Arguments:
        chat_id: The chat id from the path.

    Returns:
        An empty 202 response.

    Raises:
        APIError: 404 when no such chat exists.
    """
    if get_store().get_chat(chat_id) is None:
        raise _unknown_chat(chat_id)
    from orchestrator import main

    try:
        main.submit_chat_warm(chat_id)
    except Exception:
        # Best-effort: a warm that cannot be queued costs one cold first turn.
        _logger.warning("could not queue the prompt warm of chat %s", chat_id, exc_info=True)
    return Response(status_code=status.HTTP_202_ACCEPTED)


def _warm_project(project_id: str) -> None:
    """Queue a warm of a project's prompt after its notes changed, best-effort.

    Arguments:
        project_id: The project whose notes block changed.
    """
    from orchestrator import main

    try:
        main.submit_project_warm(project_id)
    except Exception:
        _logger.warning("could not queue the prompt warm of project %s", project_id, exc_info=True)


@contextlib.contextmanager
def _warm_if_notes_change(store: ChatStore, chat: Chat | None) -> Iterator[None]:
    """Warm a project's prompt when the write in the block changes its notes block.

    A chat made private or moved out drops its notes, and a deleted chat takes its
    notes with it, but only a chat that had live notes changes the block, so the
    block is compared rather than warmed after every such write. A chat with no live
    note in its project cannot change the block, so for it the notes are read once
    and the write runs with no read after it. A write that raises warms nothing,
    and a read of the block that fails is logged and skips the warm rather than
    failing the write's response.

    Arguments:
        store: The chat store.
        chat: The chat as it was before the write, or None.

    Yields:
        Nothing; the write runs inside the block.
    """
    if chat is None or chat.project_id is None:
        yield
        return
    project_id = chat.project_id
    notes: list[ProjectNote] = []
    try:
        notes = store.list_notes(project_id)
    except Exception:
        _log_unread_notes(project_id)
    # Only a chat with a live note in the project can change its block (and a failed
    # read leaves nothing to compare against).
    if not any(note.chat_id == chat.id for note in notes):
        yield
        return
    before = render_notes_block(notes)
    yield
    try:
        after = render_notes_block(store.list_notes(project_id))
    except Exception:
        _log_unread_notes(project_id)
        return
    if after != before:
        _warm_project(project_id)


def _log_unread_notes(project_id: str) -> None:
    """Log a warm hook's failed read of a project's notes; the warm is skipped.

    Arguments:
        project_id: The project whose notes could not be read.
    """
    _logger.warning(
        "could not read the notes of project %s for its prompt warm", project_id, exc_info=True
    )


@router.delete("/chats/{chat_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_chat(chat_id: str) -> Response:
    """Delete a chat and its messages (data-and-rest.md section 4.9).

    Arguments:
        chat_id: The chat id from the path.

    Returns:
        An empty 204 response.

    Raises:
        APIError: 404 when no such chat exists.
    """
    store = get_store()
    with _warm_if_notes_change(store, store.get_chat(chat_id)):
        try:
            store.delete_chat(chat_id)
        except KeyError as exc:
            raise _not_found(exc, param="chat_id") from exc
    return Response(status_code=status.HTTP_204_NO_CONTENT)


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


# --- Project notes ---------------------------------------------------------


def _unknown_note(note_id: str) -> APIError:
    """Build the 404 for a note that does not exist or was deleted.

    Arguments:
        note_id: The note id that was not found.

    Returns:
        The 404 APIError naming ``note_id``.
    """
    return _not_found(KeyError(f"unknown note: {note_id}"), param="note_id")


def _chat_title(store: ChatStore, chat_id: str | None) -> str | None:
    """Read the title of the chat a note came from.

    Arguments:
        store: The chat store.
        chat_id: The note's chat, or None.

    Returns:
        The chat's title, or None when it has none, or there is no such chat.
    """
    if chat_id is None:
        return None
    chat = store.get_chat(chat_id)
    return chat.title if chat is not None else None


@router.get("/projects/{project_id}/notes")
def list_project_notes(project_id: str) -> NotesOut:
    """List a project's live notes and the size of its notes block (section 4.13).

    Arguments:
        project_id: The project id from the path.

    Returns:
        The notes, oldest first, each with its chat's title, plus the estimated
        tokens the rendered block uses and the cap it is held under.

    Raises:
        APIError: 404 when no such project exists.
    """
    store = get_store()
    if store.get_project(project_id) is None:
        raise _not_found(KeyError(f"unknown project: {project_id}"), param="project_id")
    notes = store.list_notes(project_id)
    titles = {chat_id: _chat_title(store, chat_id) for chat_id in {n.chat_id for n in notes}}
    block = render_notes_block(notes)
    return NotesOut(
        notes=[_note_out(note, titles[note.chat_id]) for note in notes],
        tokens_used=estimate_tokens(block or ""),
        token_cap=NOTES_TOKEN_CAP,
    )


@router.patch("/notes/{note_id}")
def edit_note(note_id: str, body: NoteUpdate) -> NoteOut:
    """Replace a note's text as the owner (data-and-rest.md section 4.14).

    The note is marked ``owner_edited``, so extraction never rewrites it.

    Arguments:
        note_id: The note id from the path.
        body: The validated new text.

    Returns:
        The edited note.

    Raises:
        APIError: 404 when no such note exists or it was deleted.
    """
    store = get_store()
    note = store.edit_note(note_id, body.content)
    if note is None:
        raise _unknown_note(note_id)
    _warm_project(note.project_id)
    return _note_out(note, _chat_title(store, note.chat_id))


@router.delete("/notes/{note_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_note(note_id: str) -> Response:
    """Delete a note (data-and-rest.md section 4.15).

    The note becomes a tombstone that keeps its text, so a later extraction
    cannot write the same note back. It no longer appears in the notes list.

    Arguments:
        note_id: The note id from the path.

    Returns:
        An empty 204 response.

    Raises:
        APIError: 404 when no such note exists or it was already deleted.
    """
    store = get_store()
    note = store.get_note(note_id)
    if note is None or not store.tombstone_note(note_id):
        raise _unknown_note(note_id)
    _warm_project(note.project_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# --- Tool policy -----------------------------------------------------------


@router.put("/tools/policy")
async def put_tool_policy(body: ToolPolicySet) -> ToolPolicyOut:
    """Write one tool toggle (tools.md section 4.4).

    The mac-app and scripts call this; the phone's toggles travel as ``tool_toggle``
    change records on ``sotto/sync/1`` (sync.md section 7.4). With phone sync
    configured (``SOTTO_SIDECAR_SOCKET``), a global or project write is itself a
    ``tool_toggle`` record published through the change log, stamped with the Mac's
    endpoint id: the log decides last-write-wins, its projection writes the
    ``tool_policy`` row, and the phone receives the edit. An omitted ``updated_at``
    is stamped now (or just past the record it replaces, if that is later), so it
    wins; an omitted ``confirm`` keeps the current one. Without sync configured,
    and always for a chat scope (the wire has no chat scope), the row is written
    directly under the same rules.

    Arguments:
        body: The validated toggle: tool name, scope, enablement, optional confirm
            override, and an optional last-write-wins timestamp (seconds).

    Returns:
        The stored policy row (the winning one when a stale edit is rejected).

    Raises:
        APIError: 422 when the tool name is not registered, or the scope, scope_id,
            or confirm value is invalid (tools.md sections 4.2, 5), or
            ``invalid_tool_policy`` when a phone tool is turned on below global
            scope; 404 for an unknown project; 409 ``stale_tool_policy`` when a
            stamped write loses to a newer delete; 503 ``sync_starting`` (nothing
            written) when phone sync has not started yet.
    """
    if not is_registered_tool(body.tool_name):
        raise _unknown_tool(body.tool_name, param="tool_name")
    try:
        validate_tool_policy(body.scope, body.scope_id, body.confirm)
    except ValueError as exc:
        raise APIError(
            status_code=422,
            message=str(exc),
            type_="invalid_request_error",
            param="scope",
            code="invalid_tool_policy",
        ) from exc
    # The same rule POST and PATCH /v1/projects enforce: a project-scope "on" for a
    # phone tool would be a row the resolver ignores (tools.md 4.2).
    # A chat-scope "on" is no different: the phone never receives a chat id either, so
    # phone tools turn on only at global scope.
    if body.scope in ("project", "chat") and body.enabled and is_phone_tool(body.tool_name):
        raise _phone_tool_on(body.tool_name, param="enabled")

    writer = None if body.scope == "chat" else await _sync_writer()
    store = get_store()
    if body.scope == "project" and await store_call(store.get_project, str(body.scope_id)) is None:
        raise APIError(
            status_code=404,
            message=f"unknown project: {body.scope_id}",
            type_="not_found",
            param="scope_id",
            code="not_found",
        )
    if writer is None:
        policy = await store_call(_write_tool_policy, store, body)
        return _tool_policy_out(policy)

    published = await publish_tool_toggle(
        writer.hub,
        store,
        tool_name=body.tool_name,
        scope="project" if body.scope == "project" else "global",
        scope_id=body.scope_id,
        enabled=body.enabled,
        confirm=body.confirm if body.confirm is not None else KEEP_CONFIRM,
        mac_device_id=writer.mac_device_id,
        updated_at_ms=None if body.updated_at is None else round(body.updated_at * 1000),
    )
    if published is None:
        raise APIError(
            status_code=409,
            message=f"a newer edit removed the {body.tool_name} toggle at this scope",
            type_="invalid_request_error",
            param="updated_at",
            code="stale_tool_policy",
        )
    return _tool_policy_out(published)


def _write_tool_policy(store: ChatStore, body: ToolPolicySet) -> ToolPolicy:
    """Write a toggle straight to ``tool_policy`` (no sync, or a chat scope).

    Last-write-wins on the row: a stale edit (an older timestamp than the stored
    row) does not clobber a newer one, and an edit with no timestamp is stamped now.
    A write that names no confirm override keeps the stored one, since the upsert
    is a full replace and tools.md sections 4.2/5 forbid silently downgrading a tool
    below confirmation.

    Arguments:
        store: The canonical chat store.
        body: The validated toggle.

    Returns:
        The stored row, or the newer existing one when this edit is stale.
    """
    existing = store.get_tool_policy(body.tool_name, body.scope, body.scope_id)
    if (
        existing is not None
        and body.updated_at is not None
        and existing.updated_at > body.updated_at
    ):
        return existing
    confirm = body.confirm if body.confirm is not None else (existing.confirm if existing else None)
    return store.set_tool_policy(
        tool_name=body.tool_name,
        scope=body.scope,
        scope_id=body.scope_id,
        enabled=body.enabled,
        confirm=confirm,
        updated_at=body.updated_at,
    )


@router.get("/tools/policy")
def get_tool_policy(
    scope: str = Query(default="global"),
    scope_id: str | None = Query(default=None),
) -> EffectiveToolPolicy:
    """Read every tool's stored row and effective enablement at one scope.

    The read side of ``PUT /v1/tools/policy`` (tools.md section 4.4): a settings
    surface renders its toggles from here instead of echoing what it last wrote.
    ``row`` is the policy row stored at exactly this scope (null when none), and
    ``effective`` is what a turn at this scope would decide, by the same
    :func:`effective_enabled` rule and the same ``web_search`` withholding
    :func:`resolve_turn_tools` applies, so a project view shows an inherited global
    verdict where it has no row of its own. A chat scope is not readable here: a
    chat's rows are per-turn state, not a setting.

    Arguments:
        scope: ``global`` (default) or ``project``.
        scope_id: The project id for ``project``; must be absent for ``global``.

    Returns:
        One entry per live registry tool, in registry order.

    Raises:
        APIError: 422 ``invalid_tool_policy`` for a chat or unknown scope or a
            scope_id that does not match the scope, 404 for an unknown project.
    """
    if scope == "chat":
        raise APIError(
            status_code=422,
            message="chat scope is not readable here; read global or project scope",
            type_="invalid_request_error",
            param="scope",
            code="invalid_tool_policy",
        )
    try:
        validate_tool_policy(scope, scope_id, None)
    except ValueError as exc:
        raise APIError(
            status_code=422,
            message=str(exc),
            type_="invalid_request_error",
            param="scope",
            code="invalid_tool_policy",
        ) from exc

    store = get_store()
    if scope == "project":
        if scope_id is None or store.get_project(scope_id) is None:
            raise APIError(
                status_code=404,
                message=f"unknown project: {scope_id}",
                type_="not_found",
                param="scope_id",
                code="not_found",
            )
        policy = store.resolve_tool_policy(project_id=scope_id)
        rows, confirms = policy.enabled_project, policy.confirm_project
    else:
        policy = store.resolve_tool_policy()
        rows, confirms = policy.enabled_global, policy.confirm_global

    from orchestrator import main

    web_search_configured = load_tools_config().searxng_url is not None
    # With no dispatcher nothing can run, so nothing is effective whatever the rows say
    # (the turn resolver demotes every tool to catalog-only in the same case).
    dispatch_enabled = main._tool_dispatcher is not None
    entries = []
    for descriptor in TOOL_REGISTRY:
        name = descriptor.name
        row = (
            ToolPolicyRowOut(enabled=rows[name], confirm=confirms.get(name))
            if name in rows
            else None
        )
        # resolve_turn_tools withholds web_search entirely without a backend, so it
        # is not callable here either whatever the rows say.
        withheld = is_withheld(descriptor, web_search_configured=web_search_configured)
        effective = effective_enabled(descriptor, policy) and not withheld and dispatch_enabled
        entries.append(
            EffectiveToolPolicyEntry(
                name=name, executor=descriptor.executor, row=row, effective=effective
            )
        )
    return EffectiveToolPolicy(tools=entries)


# --- Tool catalog ----------------------------------------------------------


@router.get("/tools")
def list_tools() -> ToolCatalog:
    """List every tool this build can run (tools.md section 4.5).

    The registry is the single source of truth for what a tool is, so a settings
    surface that renders per-scope toggles (the mac-app's per-project overrides,
    say) reads the list from here rather than shipping its own copy to drift.
    Enablement is not part of the answer: it is per scope and resolved separately
    (section 4.2). A declared but unbuilt tool (``available=False``) is not in the
    live registry and so is omitted, keeping a toggle off the screen for something
    that could only answer ``unavailable`` (section 6.3).

    Each entry carries ``unavailable_reason``: null when this Mac can run the tool,
    else a machine code (``no_search_backend`` for ``web_search`` with no backend).

    Returns:
        The live registry in declaration order, without the callable JSON Schema.
    """
    web_search_configured = load_tools_config().searxng_url is not None
    return ToolCatalog(
        tools=[
            ToolCatalogEntry(
                name=descriptor.name,
                display_name=descriptor.display_name,
                description=descriptor.description,
                risk=descriptor.risk,
                executor=descriptor.executor,
                backed_by=descriptor.backed_by,
                capability=descriptor.capability,
                unavailable_reason=unavailable_reason(
                    descriptor, web_search_configured=web_search_configured
                ),
            )
            for descriptor in TOOL_REGISTRY
        ]
    )
