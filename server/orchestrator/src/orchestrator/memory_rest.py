# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""REST handlers for the memory management surface (memory.md section 7).

This is the CRUD surface the phone and mac-app drive to view, edit, and forget
stored memories, separate from both the OpenAI-compatible completion surface and
the request-time recall path. The handlers depend only on the
:class:`~orchestrator.memory.MemoryStore` contract; they never touch SQL or the
in-memory dicts directly, and they never embed (the server computes embeddings on
the write path, and a client that sends an ``embedding`` field is rejected).

Errors use the api.md OpenAI envelope (``{"error": {...}}``) the app installs
globally. The store's :class:`~orchestrator.memory.MemoryValidationError` carries a
stable ``code`` (``scope_project_coupled``, ``content_empty``, ``content_too_long``)
that maps straight onto the 422 the contract documents, so no string matching is
needed. An unknown id is a 404 across get, patch, and delete.

A successful edit or delete forgets the turn-note memo while recall is on
(:func:`~orchestrator.main.forget_memory_notes`): an open chat's earlier messages
carry the memories recalled for them in their memoized notes, so a changed or
forgotten memory would otherwise keep riding them (memory.md section 6). A create
clears nothing, since a new memory is in no remembered note, and with recall off no
note carries a memory at all.
"""

from __future__ import annotations

from fastapi import APIRouter, Query, Response

from orchestrator.errors import APIError
from orchestrator.memory import (
    Memory,
    MemoryScope,
    MemorySource,
    MemoryStore,
    MemoryValidationError,
)
from orchestrator.schemas import MemoryCreate, MemoryList, MemoryOut, MemoryUpdate

router = APIRouter(prefix="/v1/memories", tags=["memories"])


def get_memory_store() -> MemoryStore:
    """Provide the process-wide memory store.

    Resolved lazily from :mod:`orchestrator.main` so this module does not import
    the app at load time (which would be circular) and so a test that swaps
    ``orchestrator.main.memory_store`` is honored on the next request.

    Returns:
        The active MemoryStore.
    """
    from orchestrator import main

    return main.memory_store


def _forget_memory_notes() -> None:
    """Forget the turn-note memo after an edit or delete, while recall is on."""
    from orchestrator import main

    main.forget_memory_notes()


def _memory_out(memory: Memory) -> MemoryOut:
    """Render a stored memory as its wire response, without the vector."""
    return MemoryOut(
        id=memory.id,
        scope=memory.scope.value,
        project_id=memory.project_id,
        content=memory.content,
        source=memory.source.value,
        embedding_model=memory.embedding_model,
        created_at=memory.created_at,
        updated_at=memory.updated_at,
        last_used_at=memory.last_used_at,
        use_count=memory.use_count,
        pinned=memory.pinned,
    )


# The offending field each store validation code points at, for the envelope's
# ``param`` (api.md section 9). Coupling faults are about the scope/project pairing;
# the content-bound faults are about the content itself.
_VALIDATION_PARAM: dict[str, str] = {
    "scope_project_coupled": "scope",
    "content_empty": "content",
    "content_too_long": "content",
}


def _validation_error(exc: MemoryValidationError) -> APIError:
    """Translate a store validation error into a 422 in the error envelope.

    The store's stable code (``scope_project_coupled``, ``content_empty``,
    ``content_too_long``) is carried through verbatim so a client can branch on it
    without parsing the message, and the envelope's ``param`` names the field the
    code is actually about rather than a single hardcoded guess.

    Arguments:
        exc: The MemoryValidationError raised by the store.

    Returns:
        The corresponding 422 APIError.
    """
    return APIError(
        status_code=422,
        message=str(exc),
        type_="invalid_request_error",
        param=_VALIDATION_PARAM.get(exc.code),
        code=exc.code,
    )


def _reject_embedding(embedding: object | None) -> None:
    """Reject a client-supplied embedding (memory.md section 7).

    Clients never compute or send embeddings; the server does. A body carrying one
    is a contract violation surfaced with the documented stable code rather than a
    generic schema error.

    Arguments:
        embedding: The body's ``embedding`` field, or None when absent.

    Raises:
        APIError: 422 ``embedding_not_accepted`` when an embedding is present.
    """
    if embedding is not None:
        raise APIError(
            status_code=422,
            message="clients must not send an embedding; the server computes it",
            type_="invalid_request_error",
            param="embedding",
            code="embedding_not_accepted",
        )


def _not_found(memory_id: str) -> APIError:
    """Build the 404 for an unknown memory id in the error envelope."""
    return APIError(
        status_code=404,
        message=f"unknown memory: {memory_id}",
        type_="not_found",
        param="id",
        code="not_found",
    )


def _require_project_exists(project_id: str | None, scope: str | None) -> None:
    """Reject a project-scoped memory bound to a project that does not exist.

    Mirrors the chat store's existence check (``ChatStore.create_chat`` raises for
    an unknown project) so a memory can never be bound to a typo'd or not-yet-created
    project id and become unreachable (memory.md section 7). The check applies only
    to a project-scoped memory: a global memory carries no project, and a global
    scope with a stray ``project_id`` is a coupling fault the store surfaces as a
    422, so it is left to run rather than masked with a 404 here.

    Arguments:
        project_id: The body's ``project_id``, or None when absent.
        scope: The body's ``scope`` literal, or None when the field is absent.

    Raises:
        APIError: 404 ``project_not_found`` when a project-scoped memory names a
            project the store does not have.
    """
    if project_id is None or scope == "global":
        return
    from orchestrator import main

    if main.store.get_project(project_id) is None:
        raise APIError(
            status_code=404,
            message=f"project '{project_id}' does not exist",
            type_="not_found",
            param="project_id",
            code="project_not_found",
        )


@router.get("")
def list_memories(
    scope: str | None = Query(default=None),
    project_id: str | None = Query(default=None),
) -> MemoryList:
    """List stored memories, optionally filtered (memory.md section 7).

    Arguments:
        scope: Restrict to this scope (``global`` or ``project``), or None for any.
        project_id: Restrict to this project, or None for any project.

    Returns:
        The matching live memories in a ``{"data": [...]}`` envelope.

    Raises:
        APIError: 422 ``invalid_scope`` when ``scope`` is not a known scope.
    """
    memories = get_memory_store().list_memories(scope=_query_scope(scope), project_id=project_id)
    return MemoryList(data=[_memory_out(memory) for memory in memories])


def _query_scope(value: str | None) -> MemoryScope | None:
    """Parse a ``scope`` query value into the domain enum, or None when absent.

    Unlike the request bodies (whose scope is a Pydantic literal), a query string
    is unvalidated, so an unknown value is rejected here with the error envelope
    rather than passed to the store.

    Arguments:
        value: The raw ``scope`` query value, or None.

    Returns:
        The parsed scope, or None when the filter is absent.

    Raises:
        APIError: 422 ``invalid_scope`` when the value is not a known scope.
    """
    if value is None:
        return None
    try:
        return MemoryScope(value)
    except ValueError as exc:
        raise APIError(
            status_code=422,
            message=f"unknown scope: {value}",
            type_="invalid_request_error",
            param="scope",
            code="invalid_scope",
        ) from exc


def _scope(value: str | None) -> MemoryScope | None:
    """Map a body's validated scope literal to the domain enum, or None."""
    return MemoryScope(value) if value is not None else None


@router.post("", status_code=201)
def create_memory(body: MemoryCreate) -> MemoryOut:
    """Create a memory (memory.md section 7).

    Arguments:
        body: The validated create payload.

    Returns:
        The created memory.

    Raises:
        APIError: 422 ``embedding_not_accepted`` when the body carries an embedding,
            the store's coupling/content code when the memory is invalid, or 404
            ``project_not_found`` when a project-scoped memory names an unknown
            project.
    """
    _reject_embedding(body.embedding)
    _require_project_exists(body.project_id, body.scope)
    memory = Memory(
        content=body.content,
        scope=MemoryScope(body.scope),
        project_id=body.project_id,
        source=MemorySource(body.source),
    )
    try:
        stored = get_memory_store().add_memory(memory)
    except MemoryValidationError as exc:
        raise _validation_error(exc) from exc
    return _memory_out(stored)


@router.get("/{memory_id}")
def get_memory(memory_id: str) -> MemoryOut:
    """Get one memory (memory.md section 7).

    Arguments:
        memory_id: The memory id from the path.

    Returns:
        The memory.

    Raises:
        APIError: 404 when no such live memory exists.
    """
    memory = get_memory_store().get_memory(memory_id)
    if memory is None:
        raise _not_found(memory_id)
    return _memory_out(memory)


@router.patch("/{memory_id}")
def update_memory(memory_id: str, body: MemoryUpdate) -> MemoryOut:
    """Edit a memory (memory.md section 7).

    Only the fields present in the body change. Editing ``content`` re-embeds
    server-side (memory.md section 1.1); scope and project_id move together.

    Arguments:
        memory_id: The memory id from the path.
        body: The validated patch payload.

    Returns:
        The updated memory.

    Raises:
        APIError: 422 ``embedding_not_accepted`` when the body carries an embedding
            or the store's coupling/content code on an invalid edit, 404
            ``project_not_found`` when the edit names an unknown project, and 404
            when no such live memory exists.
    """
    _reject_embedding(body.embedding)
    _require_project_exists(body.project_id, body.scope)
    try:
        updated = get_memory_store().update_memory(
            memory_id,
            content=body.content,
            scope=_scope(body.scope),
            project_id=body.project_id,
            pinned=body.pinned,
        )
    except KeyError as exc:
        raise _not_found(memory_id) from exc
    except MemoryValidationError as exc:
        raise _validation_error(exc) from exc
    _forget_memory_notes()
    return _memory_out(updated)


@router.delete("/{memory_id}", status_code=204)
def delete_memory(memory_id: str) -> Response:
    """Forget a memory immediately and hard (memory.md sections 3.6, 7).

    Arguments:
        memory_id: The memory id from the path.

    Returns:
        An empty 204 response.

    Raises:
        APIError: 404 when no such live memory exists, consistent with get and patch.
    """
    store = get_memory_store()
    if store.get_memory(memory_id) is None:
        raise _not_found(memory_id)
    store.delete_memory(memory_id)
    _forget_memory_notes()
    return Response(status_code=204)
