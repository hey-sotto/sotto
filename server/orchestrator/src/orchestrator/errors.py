# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""The OpenAI-compatible error envelope and its FastAPI integration.

Every error this service returns, streamed or not, uses the single envelope from
``docs/specs/api.md`` section 9::

    {"error": {"message": ..., "type": ..., "param": ..., "code": ...}}

This replaces FastAPI's default ``{"detail": ...}`` shape. :class:`APIError` is the
one exception the endpoint raises for a known contract violation; the handlers
registered by :func:`install_error_handlers` render it, plus re-wrap FastAPI's
``RequestValidationError`` and Starlette's ``HTTPException`` into the same shape so
no default body ever leaks (api.md section 9.1).
"""

from __future__ import annotations

import logging

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy.exc import StatementError
from starlette.exceptions import HTTPException

from orchestrator import crypto
from orchestrator.store import ChatNotInProject, InvalidChatOrigin, NotesWriteRefused, StoreBusy

logger = logging.getLogger(__name__)

# Maps an HTTP status to the envelope ``type`` for a generic HTTPException that did
# not carry a structured envelope of its own (api.md section 9.1).
_STATUS_TO_TYPE: dict[int, str] = {
    400: "invalid_request_error",
    404: "not_found",
    429: "rate_limit_error",
    500: "server_error",
    502: "upstream_error",
}


def error_body(
    message: str, *, type_: str, param: str | None, code: str | None
) -> dict[str, object]:
    """Build the error-envelope body (api.md section 9).

    Arguments:
        message: Human-readable explanation.
        type_: One of the envelope error types, for example ``invalid_request_error``.
        param: The offending field, or None when not field-specific.
        code: A stable machine code, or None.

    Returns:
        The ``{"error": {...}}`` mapping ready to serialize as the response body.
    """
    return {"error": {"message": message, "type": type_, "param": param, "code": code}}


class APIError(Exception):
    """A contract violation rendered as the OpenAI error envelope.

    Raised by the endpoint for a known, client-facing failure (a missing field, a
    routing conflict, an unknown id) so the handler can return the exact status and
    envelope the contract specifies, rather than FastAPI's default shape.

    Arguments:
        status_code: The HTTP status to return.
        message: Human-readable explanation.
        type_: The envelope error type (api.md section 9).
        code: A stable machine code, or None.
        param: The offending field, or None.
        headers: Extra response headers (a ``Retry-After``, say), or None.
    """

    def __init__(
        self,
        *,
        status_code: int,
        message: str,
        type_: str,
        code: str | None = None,
        param: str | None = None,
        headers: dict[str, str] | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.message = message
        self.type_ = type_
        self.code = code
        self.param = param
        self.headers = headers

    def as_response(self) -> JSONResponse:
        """Render this error as its enveloped JSON response.

        Returns:
            A JSONResponse carrying the status and the error envelope.
        """
        return JSONResponse(
            status_code=self.status_code,
            content=error_body(self.message, type_=self.type_, param=self.param, code=self.code),
            headers=self.headers,
        )


BUSY_RETRY_AFTER_S = 1
"""The ``Retry-After`` seconds a ``busy_retry`` 503 carries."""


def store_refusal(exc: Exception) -> APIError | None:
    """Translate a store refusal into its contract error, or None for anything else.

    The chat store raises a few typed refusals that are the client's to act on
    rather than server faults (data-and-rest.md section 4.10):

    - :class:`~orchestrator.store.ChatNotInProject`: a share of a chat that is
      not in a project other than the default one, ``409`` ``chat_not_in_project``.
    - :class:`~orchestrator.store.NotesWriteRefused`: a notes write lost to the
      owner changing the chat meanwhile, ``409`` ``notes_write_refused``.
    - :class:`~orchestrator.store.InvalidChatOrigin`: a chat origin other than
      ``app`` or ``wake``, ``400`` ``invalid_origin``.
    - :class:`~orchestrator.store.StoreBusy`: the store gave up taking its locks
      because the chat kept moving, ``503`` ``busy_retry`` with ``Retry-After``.

    Arguments:
        exc: The exception a store call raised.

    Returns:
        The APIError to answer with, or None when ``exc`` is not a store refusal.
    """
    if isinstance(exc, ChatNotInProject):
        return APIError(
            status_code=409,
            message="only a chat in a project can be shared; move it into one first",
            type_="invalid_request_error",
            param="shared",
            code="chat_not_in_project",
        )
    if isinstance(exc, NotesWriteRefused):
        return APIError(
            status_code=409,
            message=str(exc),
            type_="invalid_request_error",
            code="notes_write_refused",
        )
    if isinstance(exc, InvalidChatOrigin):
        return APIError(
            status_code=400,
            message=str(exc),
            type_="invalid_request_error",
            code="invalid_origin",
            param="origin",
        )
    if isinstance(exc, StoreBusy):
        return APIError(
            status_code=503,
            message="the chat changed while it was being updated; retry",
            type_="service_unavailable",
            code="busy_retry",
            headers={"Retry-After": str(BUSY_RETRY_AFTER_S)},
        )
    return None


ROTATION_RETRY_AFTER_S = 2
"""The ``Retry-After`` seconds a ``rotation_in_progress`` answer carries."""


def rotation_retry_error() -> APIError:
    """Return the retryable refusal for a request that met a running key rotation."""
    return APIError(
        status_code=503,
        message="the store key is being rotated; retry shortly",
        type_="service_unavailable",
        code="rotation_in_progress",
        headers={"Retry-After": str(ROTATION_RETRY_AFTER_S)},
    )


def is_sealing_paused(exc: BaseException | None) -> bool:
    """Return whether ``exc``, or anything it wraps, is :class:`crypto.SealingPausedError`.

    SQLAlchemy wraps an error raised by a bind processor in a ``StatementError`` and keeps
    the original as ``orig`` (and as the cause), so both links are followed.

    Arguments:
        exc: The exception a request raised.

    Returns:
        True when a rotation refused a seal somewhere in the chain.
    """
    seen: set[int] = set()
    while exc is not None and id(exc) not in seen:
        seen.add(id(exc))
        if isinstance(exc, crypto.SealingPausedError):
            return True
        exc = getattr(exc, "orig", None) or exc.__cause__
    return False


def install_error_handlers(app: FastAPI) -> None:
    """Register the envelope handlers on the app (api.md section 9).

    Installs handlers for :class:`APIError` (the endpoint's own contract
    failures), the chat store's typed refusals (rendered by
    :func:`store_refusal`, so no route has to catch them one by one),
    ``RequestValidationError`` (body-schema failures, re-wrapped to ``422``
    ``schema_validation``), Starlette ``HTTPException`` (any other HTTP error,
    re-wrapped so no default ``{"detail": ...}`` body escapes), and any other
    exception (a ``500`` ``internal_error``).

    Arguments:
        app: The FastAPI application to register the handlers on.
    """

    @app.exception_handler(APIError)
    async def _handle_api_error(_request: Request, exc: APIError) -> JSONResponse:
        return exc.as_response()

    async def _handle_store_refusal(_request: Request, exc: Exception) -> JSONResponse:
        error = store_refusal(exc)
        if error is None:  # pragma: no cover - registered only for refusal types
            raise exc
        return error.as_response()

    for refusal in (ChatNotInProject, NotesWriteRefused, InvalidChatOrigin, StoreBusy):
        app.add_exception_handler(refusal, _handle_store_refusal)

    @app.exception_handler(RequestValidationError)
    async def _handle_validation_error(
        _request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        errors = exc.errors()
        param = _first_body_field(errors)
        message = errors[0]["msg"] if errors else "request failed schema validation"
        return JSONResponse(
            status_code=422,
            content=error_body(
                message,
                type_="invalid_request_error",
                param=param,
                code="schema_validation",
            ),
        )

    @app.exception_handler(HTTPException)
    async def _handle_http_exception(_request: Request, exc: HTTPException) -> JSONResponse:
        return JSONResponse(
            status_code=exc.status_code,
            content=error_body(
                str(exc.detail),
                type_=_STATUS_TO_TYPE.get(exc.status_code, "server_error"),
                param=None,
                code=None,
            ),
        )

    def _unexpected_response() -> JSONResponse:
        # Any uncaught fault (for example a store write failure) must still return
        # the OpenAI envelope, not Starlette's plaintext "Internal Server Error"
        # (api.md section 9). The real cause is logged server-side, never leaked.
        logger.exception("unhandled error serving request")
        return JSONResponse(
            status_code=500,
            content=error_body(
                "internal server error",
                type_="server_error",
                param=None,
                code="internal_error",
            ),
        )

    async def _handle_rotation_refusal(_request: Request, exc: Exception) -> JSONResponse:
        # A seal refused during a key rotation (issue #468) is the caller's to retry.
        # SQLAlchemy wraps a bind-processor error in a StatementError, so both are routed
        # here; any other StatementError is an ordinary unexpected fault.
        if is_sealing_paused(exc):
            _lift_stale_pause()
            return rotation_retry_error().as_response()
        return _unexpected_response()

    app.add_exception_handler(crypto.SealingPausedError, _handle_rotation_refusal)
    app.add_exception_handler(StatementError, _handle_rotation_refusal)

    @app.exception_handler(Exception)
    async def _handle_unexpected(_request: Request, exc: Exception) -> JSONResponse:
        if is_sealing_paused(exc):
            _lift_stale_pause()
            return rotation_retry_error().as_response()
        return _unexpected_response()


def _lift_stale_pause() -> None:
    """Lift a sealing pause no rotation owns, so the client's retry can succeed (#468)."""
    from orchestrator import key_rotation  # local: key_rotation is not needed at import time

    key_rotation.lift_stale_sealing_pause()


def _first_body_field(errors: list[dict[str, object]]) -> str | None:
    """Return the first offending body field name from validation errors, if any.

    Pydantic locations look like ``("body", "messages", 0)``; the field is the
    element right after the ``body`` marker. Returns None when no error points at a
    named body field.

    Arguments:
        errors: The list returned by ``RequestValidationError.errors()``.

    Returns:
        The offending field name, or None.
    """
    for error in errors:
        location = error.get("loc", ())
        if isinstance(location, (list, tuple)) and len(location) >= 2 and location[0] == "body":
            return str(location[1])
    return None
