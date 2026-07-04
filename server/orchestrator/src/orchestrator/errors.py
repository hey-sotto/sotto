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
from starlette.exceptions import HTTPException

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
    """

    def __init__(
        self,
        *,
        status_code: int,
        message: str,
        type_: str,
        code: str | None = None,
        param: str | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.message = message
        self.type_ = type_
        self.code = code
        self.param = param

    def as_response(self) -> JSONResponse:
        """Render this error as its enveloped JSON response.

        Returns:
            A JSONResponse carrying the status and the error envelope.
        """
        return JSONResponse(
            status_code=self.status_code,
            content=error_body(self.message, type_=self.type_, param=self.param, code=self.code),
        )


def install_error_handlers(app: FastAPI) -> None:
    """Register the envelope handlers on the app (api.md section 9).

    Installs three handlers: :class:`APIError` (the endpoint's own contract
    failures), ``RequestValidationError`` (body-schema failures, re-wrapped to
    ``422`` ``schema_validation``), and Starlette ``HTTPException`` (any other HTTP
    error, re-wrapped so no default ``{"detail": ...}`` body escapes).

    Arguments:
        app: The FastAPI application to register the handlers on.
    """

    @app.exception_handler(APIError)
    async def _handle_api_error(_request: Request, exc: APIError) -> JSONResponse:
        return exc.as_response()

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

    @app.exception_handler(Exception)
    async def _handle_unexpected(_request: Request, exc: Exception) -> JSONResponse:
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
