# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""REST handlers for the model-management surface (issue #226).

The app drives these to pick a single **active model** that every turn uses
(overriding the fast/quality tier routing), keep it pinned resident on the mini
(fixing cold-load latency), and download new models with a completion the app can
notify on. This is Sotto's own management surface, distinct from the
OpenAI-compatible completion surface: ``GET /v1/models`` returns the Sotto shape
(``{models, active, loaded}``), not OpenAI's ``{"object": "list", ...}``.

The handlers depend only on the :class:`ModelManagementClient` port and the
:class:`~orchestrator.model_prefs.ModelPrefs` store, both resolved lazily from
:mod:`orchestrator.main` so this module does not import the app at load time and
so a test can swap either via ``app.dependency_overrides``. Errors use the api.md
OpenAI envelope: an unknown tag surfaces as ``404`` ``model_not_found``, and an
unreachable backend as ``502`` ``model_backend_unavailable``.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from typing import Any, Protocol

from fastapi import APIRouter, Depends
from fastapi.responses import StreamingResponse

from orchestrator.errors import APIError
from orchestrator.model.backends.ollama import ModelBackendError
from orchestrator.model_prefs import ModelPrefs
from orchestrator.schemas import (
    ActiveModelRequest,
    ActiveModelResponse,
    LoadedModel,
    ModelInfo,
    ModelPullRequest,
    ModelsList,
)

router = APIRouter(prefix="/v1/models", tags=["models"])

# newline-delimited JSON: one progress object per line, the shape a streaming
# HTTP client drains incrementally without an SSE framing layer.
_NDJSON_MEDIA_TYPE = "application/x-ndjson"


class ModelManagementClient(Protocol):
    """The native model-management port the handlers depend on (issue #226).

    The real :class:`~orchestrator.model.backends.ollama.OllamaModelClient`
    implements it over Ollama's native ``/api/*`` endpoints; tests inject a fake.
    Kept separate from :class:`~orchestrator.model.types.ModelClient` (stream and
    health) so the completion path never gains a dependency on model management.
    """

    async def list_models(self) -> list[dict[str, Any]]:
        """Return the installed models."""
        ...

    async def loaded_models(self) -> list[dict[str, Any]]:
        """Return the resident models."""
        ...

    async def pin(self, model: str) -> None:
        """Load a model and keep it resident."""
        ...

    def pull(self, model: str) -> AsyncIterator[dict[str, Any]]:
        """Stream download progress for a model."""
        ...


def get_model_management_client() -> ModelManagementClient:
    """Provide the process-wide model-management client.

    Resolved lazily from :mod:`orchestrator.main` so this module does not import
    the app at load time and so a test overriding the dependency is honored.

    Returns:
        The active model-management client.
    """
    from orchestrator import main

    return main._model_client


def get_model_prefs() -> ModelPrefs:
    """Provide the process-wide model-preferences store.

    Resolved lazily from :mod:`orchestrator.main` so a test that swaps
    ``orchestrator.main.model_prefs`` (or overrides this dependency) is honored on
    the next request.

    Returns:
        The active :class:`~orchestrator.model_prefs.ModelPrefs`.
    """
    from orchestrator import main

    return main.model_prefs


def _backend_error(exc: ModelBackendError) -> APIError:
    """Translate a backend failure into the OpenAI error envelope.

    A ``404`` from the backend (an unknown tag) maps to ``404`` ``model_not_found``
    (api.md section 9); anything else (backend down, 5xx) maps to ``502``
    ``model_backend_unavailable``.

    Arguments:
        exc: The backend error raised by the management client.

    Returns:
        The APIError to raise so the handler returns the right status and code.
    """
    if exc.status_code == 404:
        return APIError(
            status_code=404,
            message=str(exc),
            type_="not_found",
            code="model_not_found",
        )
    return APIError(
        status_code=502,
        message=str(exc),
        type_="upstream_error",
        code="model_backend_unavailable",
    )


@router.get("", response_model=ModelsList)
async def list_models(
    client: ModelManagementClient = Depends(get_model_management_client),
    prefs: ModelPrefs = Depends(get_model_prefs),
) -> ModelsList:
    """List installed models, the pinned active model, and the resident set.

    Arguments:
        client: The model-management client.
        prefs: The persisted model preferences (the active model).

    Returns:
        The Sotto ``{models, active, loaded}`` listing (issue #226).

    Raises:
        APIError: ``502`` when the backend is unreachable.
    """
    try:
        # The installed set and the resident set are independent backend calls, so
        # overlap them rather than paying both latencies in series.
        installed, loaded = await asyncio.gather(client.list_models(), client.loaded_models())
    except ModelBackendError as exc:
        raise _backend_error(exc) from exc
    return ModelsList(
        models=[ModelInfo(**entry) for entry in installed],
        active=prefs.get_active(),
        loaded=[LoadedModel(**entry) for entry in loaded],
    )


@router.post("/active", response_model=ActiveModelResponse)
async def set_active_model(
    body: ActiveModelRequest,
    client: ModelManagementClient = Depends(get_model_management_client),
    prefs: ModelPrefs = Depends(get_model_prefs),
) -> ActiveModelResponse:
    """Pin a single active model (loading it resident), or restore tier routing.

    Picking a model both switches every turn to it and pins it loaded, so the pin
    happens first: a bad tag fails here before the preference is persisted, so a
    failed switch never leaves a broken active model. Passing ``null`` clears the
    override and restores the fast/quality routing without touching the backend.

    Arguments:
        body: The requested active model, or null to restore routing.
        client: The model-management client.
        prefs: The persisted model preferences.

    Returns:
        The active model now in effect.

    Raises:
        APIError: ``404`` for an unknown tag, ``502`` when the backend is
            unreachable.
    """
    if body.model is not None:
        try:
            await client.pin(body.model)
        except ModelBackendError as exc:
            raise _backend_error(exc) from exc
    prefs.set_active(body.model)
    return ActiveModelResponse(active=prefs.get_active())


@router.post("/pull")
async def pull_model(
    body: ModelPullRequest,
    client: ModelManagementClient = Depends(get_model_management_client),
) -> StreamingResponse:
    """Download a model, streaming newline-delimited progress (issue #226).

    Each line is one backend progress object (``status`` and, while transferring,
    ``total`` / ``completed``); the app renders a progress row and notifies on the
    terminal line. A backend failure is delivered as a terminal
    ``{"status": "error", ...}`` line rather than an HTTP error, so a client
    draining the stream always sees a clean end.

    Arguments:
        body: The tag to pull.
        client: The model-management client.

    Returns:
        A streaming newline-delimited-JSON response of pull progress.
    """

    async def progress() -> AsyncIterator[bytes]:
        async for event in client.pull(body.model):
            yield (json.dumps(event) + "\n").encode()

    return StreamingResponse(progress(), media_type=_NDJSON_MEDIA_TYPE)
