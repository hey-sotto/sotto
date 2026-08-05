# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Ollama model backend.

Talks to Ollama's OpenAI-compatible endpoint and normalizes its streamed
chunks into the ModelEvent sequence defined in docs/specs/agent-loop.md. This
backend is the reference implementation and is exercised in CI only through a
mocked transport. Live runs against a real Ollama are marked gpu and run on a
self-hosted Mac runner.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from types import TracebackType
from typing import Any

import httpx

from orchestrator.model.types import (
    Completed,
    ModelEvent,
    ModelMessage,
    ModelRequest,
    TextDelta,
    ToolCall,
    ToolCallEmitted,
)
from orchestrator.schemas import Usage

_COMPLETIONS_PATH = "/v1/chat/completions"
_MODELS_PATH = "/v1/models"
# Ollama's native (non-OpenAI) endpoints. These live at the host root, not under
# ``/v1``, and are the only way to list installed models, see what is resident, pin
# a model loaded, and pull a new one (issue #226). A gateway proxy that only
# forwards ``/v1`` will not see these, so the base URL must reach a real Ollama.
_TAGS_PATH = "/api/tags"
_PS_PATH = "/api/ps"
_GENERATE_PATH = "/api/generate"
_PULL_PATH = "/api/pull"
_VALID_FINISH = frozenset({"stop", "tool_calls", "length", "error"})

# LLM generation and cold model loads run far longer than httpx's 5s default, so
# a self-created client uses a generous read timeout; otherwise a real turn that
# takes more than 5s aborts as Completed("error"). Streaming is cancellable by
# the consumer (the agent loop tears the connection down when it stops
# iterating), which bounds runaways. Injected clients keep their own timeout.
_DEFAULT_TIMEOUT = httpx.Timeout(600.0, connect=10.0)


class ModelBackendError(RuntimeError):
    """A native model-management call to Ollama failed (issue #226).

    Raised by :meth:`OllamaModelClient.list_models`, ``loaded_models``, and
    ``pin`` when the backend returns a non-2xx status or is unreachable, so the
    caller can surface a clean error rather than a raw transport exception.
    ``status_code`` is the backend HTTP status when there was one (for example
    ``404`` for an unknown tag), or None for a transport-level failure.

    Arguments:
        message: Human-readable explanation.
        status_code: The backend HTTP status, or None for a transport failure.
    """

    def __init__(self, message: str, *, status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code


def _serialize_message(message: ModelMessage) -> dict[str, Any]:
    """Map a ModelMessage to the OpenAI chat message shape."""
    out: dict[str, Any] = {"role": message.role}
    if message.content is not None:
        out["content"] = message.content
    elif message.role == "assistant" and message.tool_calls:
        # The OpenAI contract carries an explicit null content on a tool-call turn.
        out["content"] = None
    if message.tool_calls:
        out["tool_calls"] = [
            {
                "id": call.id,
                "type": "function",
                "function": {"name": call.name, "arguments": json.dumps(call.arguments)},
            }
            for call in message.tool_calls
        ]
    if message.tool_call_id is not None:
        out["tool_call_id"] = message.tool_call_id
    if message.name is not None:
        out["name"] = message.name
    return out


def _build_body(request: ModelRequest) -> dict[str, Any]:
    """Build the OpenAI-compatible request body from a ModelRequest."""
    body: dict[str, Any] = {
        "model": request.model,
        "messages": [_serialize_message(m) for m in request.messages],
        "stream": True,
        "stream_options": {"include_usage": True},
        "temperature": request.temperature,
        "top_p": request.top_p,
    }
    if request.max_tokens is not None:
        body["max_tokens"] = request.max_tokens
    if request.stop:
        body["stop"] = request.stop
    if request.seed is not None:
        body["seed"] = request.seed
    if request.tools:
        body["tools"] = [
            {
                "type": "function",
                "function": {
                    "name": tool.name,
                    "description": tool.description,
                    "parameters": tool.parameters,
                },
            }
            for tool in request.tools
        ]
    return body


def _usage_from(payload: dict[str, Any]) -> Usage:
    """Build a Usage from an OpenAI usage object."""
    return Usage(
        prompt_tokens=payload.get("prompt_tokens", 0),
        completion_tokens=payload.get("completion_tokens", 0),
        total_tokens=payload.get("total_tokens", 0),
    )


def _is_resident(model: str, loaded: list[dict[str, Any]]) -> bool:
    """Whether ``model`` appears in the resident set from ``/api/ps``.

    Compared by exact name, tolerating Ollama's implicit ``:latest`` tag on either
    side so ``gemma4`` matches a resident ``gemma4:latest``. A precise, non-prefix
    compare so ``gemma4:26b`` is never treated as resident because ``gemma4:26b-mlx``
    happens to be loaded (they are different models, the exact case this guards).

    Arguments:
        model: The requested tag.
        loaded: The ``/api/ps`` entries, each carrying a ``name``.

    Returns:
        True if a resident model's name is the same tag.
    """
    requested = model.removesuffix(":latest")
    names = {str(entry["name"]).removesuffix(":latest") for entry in loaded if entry.get("name")}
    return requested in names


class OllamaModelClient:
    """A ModelClient backed by Ollama's OpenAI-compatible API."""

    def __init__(
        self,
        base_url: str,
        *,
        api_key: str = "",
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        """Initialize the client.

        Arguments:
            base_url: Base URL of the Ollama-compatible backend, from config not
                hardcoded. May carry a path prefix (for example an ollama-admin
                observable proxy at ``http://host:3000/api/proxy``); request URLs
                are built by appending the OpenAI path so the prefix is preserved.
            api_key: Optional bearer token sent as ``Authorization: Bearer`` on
                every request. Empty for a direct Ollama; set for an
                authenticated gateway.
            http_client: Optional injected client, used by tests. When omitted a
                client is created and owned by this instance.
        """
        self._base_url = base_url.rstrip("/")
        if http_client is not None:
            self._client = http_client
            self._owns_client = False
        else:
            headers = {"Authorization": f"Bearer {api_key}"} if api_key else None
            self._client = httpx.AsyncClient(timeout=_DEFAULT_TIMEOUT, headers=headers)
            self._owns_client = True

    def _url(self, path: str) -> str:
        """Build a full request URL, preserving any base-URL path prefix.

        httpx drops a base-URL path when the request path is absolute, which
        would lose a gateway prefix like ``/api/proxy``, so the URL is composed
        explicitly here.

        Arguments:
            path: The OpenAI path, for example ``/v1/chat/completions``.

        Returns:
            The absolute URL to request.
        """
        return f"{self._base_url}{path}"

    async def stream(self, request: ModelRequest) -> AsyncIterator[ModelEvent]:
        """Stream a completion, normalizing Ollama chunks into ModelEvents.

        Always terminates in exactly one Completed event. Any backend failure
        (non-2xx, transport error, malformed chunk, or a tool call missing its
        id, name, or valid JSON arguments) maps to Completed("error") rather
        than raising, so the agent loop's ordering contract holds.

        Arguments:
            request: The completion request.

        Yields:
            TextDelta and ToolCallEmitted events, then one Completed.
        """
        finish_reason = "stop"
        usage = Usage()
        # Whether a terminal signal (a finish_reason or the [DONE] sentinel) was
        # seen. A stream that ends without one was truncated; defaulting to "stop"
        # would mask the failure and silently drop accumulated tool-call fragments.
        saw_terminal = False
        # Accumulate fragmented tool calls by their stream index.
        pending: dict[int, dict[str, Any]] = {}

        try:
            async with self._client.stream(
                "POST", self._url(_COMPLETIONS_PATH), json=_build_body(request)
            ) as resp:
                if resp.status_code >= 400:
                    await resp.aread()  # drain so the connection is reusable
                    yield Completed("error", usage)
                    return

                async for raw_line in resp.aiter_lines():
                    line = raw_line.strip()
                    if not line.startswith("data:"):
                        continue
                    payload = line[len("data:") :].strip()
                    if payload == "[DONE]":
                        saw_terminal = True
                        break
                    data = json.loads(payload)

                    if data.get("usage"):
                        usage = _usage_from(data["usage"])

                    choices = data.get("choices") or []
                    if not choices:
                        continue
                    choice = choices[0]
                    delta = choice.get("delta") or {}

                    content = delta.get("content")
                    if content:
                        yield TextDelta(content)

                    for fragment in delta.get("tool_calls") or []:
                        index = fragment.get("index", 0)
                        entry = pending.setdefault(
                            index, {"id": None, "name": None, "arguments": ""}
                        )
                        if fragment.get("id"):
                            entry["id"] = fragment["id"]
                        function = fragment.get("function") or {}
                        if function.get("name"):
                            entry["name"] = function["name"]
                        if function.get("arguments") is not None:
                            entry["arguments"] += function["arguments"]

                    reason = choice.get("finish_reason")
                    if reason:
                        saw_terminal = True
                        had_calls = bool(pending)
                        for idx in sorted(pending):
                            entry = pending[idx]
                            if not entry["id"] or not entry["name"]:
                                yield Completed("error", usage)
                                return
                            arguments = json.loads(entry["arguments"] or "{}")
                            yield ToolCallEmitted(
                                ToolCall(id=entry["id"], name=entry["name"], arguments=arguments)
                            )
                        pending = {}
                        if reason == "tool_calls" and not had_calls:
                            yield Completed("error", usage)
                            return
                        finish_reason = reason if reason in _VALID_FINISH else "error"
        except (httpx.HTTPError, json.JSONDecodeError):
            yield Completed("error", usage)
            return

        # A clean EOF without any terminal signal, or with tool-call fragments
        # never flushed by a finish_reason, is a truncated/misbehaving stream.
        if not saw_terminal or pending:
            yield Completed("error", usage)
            return

        yield Completed(finish_reason, usage)

    async def health(self) -> bool:
        """Return True if the backend's models endpoint is reachable (200)."""
        try:
            response = await self._client.get(self._url(_MODELS_PATH))
        except httpx.HTTPError:
            return False
        return response.status_code == 200

    async def list_models(self) -> list[dict[str, Any]]:
        """List installed models via Ollama's native ``/api/tags`` (issue #226).

        Returns:
            One entry per installed model, each ``{"name", "size", "modified_at"}``
            (missing fields normalized to None), so the app can render the picker.

        Raises:
            ModelBackendError: If the backend returns a non-2xx status or is
                unreachable.
        """
        payload = await self._get_json(_TAGS_PATH)
        models = payload.get("models") or []
        return [
            {
                "name": entry.get("name"),
                "size": entry.get("size"),
                "modified_at": entry.get("modified_at"),
            }
            for entry in models
            if entry.get("name")
        ]

    async def loaded_models(self) -> list[dict[str, Any]]:
        """List resident models via Ollama's native ``/api/ps`` (issue #226).

        Returns:
            One entry per loaded model, each ``{"name", "size_vram", "expires_at"}``
            (the ``expires_at`` is Ollama's ``UNTIL``), so the app can show which
            models are warm and until when.

        Raises:
            ModelBackendError: If the backend returns a non-2xx status or is
                unreachable.
        """
        payload = await self._get_json(_PS_PATH)
        models = payload.get("models") or []
        return [
            {
                "name": entry.get("name"),
                "size_vram": entry.get("size_vram"),
                "expires_at": entry.get("expires_at"),
            }
            for entry in models
            if entry.get("name")
        ]

    async def pin(self, model: str) -> None:
        """Load a model and keep it resident via ``/api/generate`` (issue #226).

        Posts an empty-prompt generate with ``keep_alive: -1`` so Ollama loads the
        model and never unloads it on idle. This is the native endpoint because the
        OpenAI-compatible surface ignores ``keep_alive``, so it cannot pin a model
        warm. Picking an active model both switches and pins it, fixing the
        cold-load latency (issue #226).

        A ``200`` from ``/api/generate`` is not proof the model stayed resident: a
        tag the backend cannot actually load (not pulled, or an ``*-mlx`` tag on an
        Ollama build too old to have the MLX engine) can answer the empty generate
        without loading, which would leave a phantom "active but not loaded" model
        that every turn then cold-starts. So the pin is verified against ``/api/ps``:
        if the model is not in the resident set afterwards, the pin failed and this
        raises rather than reporting success, so the caller does not persist a broken
        active model.

        Arguments:
            model: The backend tag to load and pin resident.

        Raises:
            ModelBackendError: If the backend rejects the tag (for example a 404
                for an unknown model), is unreachable, or accepts the pin but does
                not hold the model resident.
        """
        try:
            response = await self._client.post(
                self._url(_GENERATE_PATH),
                json={"model": model, "prompt": "", "keep_alive": -1, "stream": False},
            )
        except httpx.HTTPError as exc:
            raise ModelBackendError(f"cannot reach the model backend: {exc}") from exc
        if response.status_code >= 400:
            raise ModelBackendError(
                f"backend rejected pin of '{model}' (HTTP {response.status_code})",
                status_code=response.status_code,
            )
        if not _is_resident(model, await self.loaded_models()):
            raise ModelBackendError(
                f"'{model}' did not become resident after pinning; check the model is "
                "pulled, and that an '*-mlx' tag is on an MLX-capable Ollama build.",
                status_code=502,
            )

    async def pull(self, model: str) -> AsyncIterator[dict[str, Any]]:
        """Download a model, yielding native ``/api/pull`` progress (issue #226).

        Streams Ollama's newline-delimited JSON progress objects (``status`` and,
        while transferring, ``total`` / ``completed``) so the app can render a
        progress row and notify on completion. A transport failure or a non-2xx
        status yields a single terminal ``{"status": "error", ...}`` object rather
        than raising, so a consumer draining the stream always sees a clean end.

        Arguments:
            model: The backend tag to pull.

        Yields:
            Progress dicts from the backend, or one ``{"status": "error"}`` object
            on failure.
        """
        try:
            async with self._client.stream(
                "POST", self._url(_PULL_PATH), json={"model": model, "stream": True}
            ) as resp:
                if resp.status_code >= 400:
                    await resp.aread()  # drain so the connection is reusable
                    yield {
                        "status": "error",
                        "error": f"backend rejected pull of '{model}' (HTTP {resp.status_code})",
                    }
                    return
                async for raw_line in resp.aiter_lines():
                    line = raw_line.strip()
                    if not line:
                        continue
                    yield json.loads(line)
        except (httpx.HTTPError, json.JSONDecodeError) as exc:
            yield {"status": "error", "error": f"pull of '{model}' failed: {exc}"}

    async def _get_json(self, path: str) -> dict[str, Any]:
        """GET a native endpoint and return its JSON object, or raise.

        Arguments:
            path: The native path, for example ``/api/tags``.

        Returns:
            The decoded JSON object.

        Raises:
            ModelBackendError: On a non-2xx status, a transport error, or a body
                that is not a JSON object.
        """
        try:
            response = await self._client.get(self._url(path))
        except httpx.HTTPError as exc:
            raise ModelBackendError(f"cannot reach the model backend: {exc}") from exc
        if response.status_code >= 400:
            raise ModelBackendError(
                f"backend returned HTTP {response.status_code} for {path}",
                status_code=response.status_code,
            )
        try:
            payload = response.json()
        except json.JSONDecodeError as exc:
            raise ModelBackendError(f"backend returned a non-JSON body for {path}") from exc
        if not isinstance(payload, dict):
            raise ModelBackendError(f"backend returned a non-object body for {path}")
        return payload

    async def aclose(self) -> None:
        """Close the underlying client if this instance owns it."""
        if self._owns_client:
            await self._client.aclose()

    async def __aenter__(self) -> OllamaModelClient:
        """Enter an async context, returning self."""
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        """Close an owned client on context exit."""
        await self.aclose()
