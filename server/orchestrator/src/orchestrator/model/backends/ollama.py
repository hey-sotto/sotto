# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors

"""Ollama model backend.

Streams completions over Ollama's **native** ``/api/chat`` endpoint (not the
OpenAI-compatible ``/v1/chat/completions``) and normalizes its NDJSON chunks into
the ModelEvent sequence defined in docs/specs/agent-loop.md. Native because it is
the only path that honors ``think: false``: Gemma 4 reasons for hundreds of tokens
before any content, and no field on Ollama's OpenAI endpoint disables that, so the
OpenAI path costs seconds of time-to-first-token (docs/benchmarks/model-tiers.md).
Management still uses the native ``/api/*`` endpoints and health the ``/v1/models``
one. This backend is exercised in CI only through a mocked transport; live runs
against a real Ollama are marked gpu and run on a self-hosted Mac runner.
"""

from __future__ import annotations

import json
import logging
from collections.abc import AsyncIterator
from types import TracebackType
from typing import Any

import httpx

from orchestrator.model.tags import canonical_tag
from orchestrator.model.types import (
    AnchorBoundaryUnsupportedError,
    Completed,
    ModelEvent,
    ModelMessage,
    ModelRequest,
    TextDelta,
    ThinkingDelta,
    ToolCall,
    ToolCallEmitted,
)
from orchestrator.schemas import Usage

logger = logging.getLogger(__name__)

# Where Gemma 4's template ends the system turn and opens the user's. The anchor cuts the
# rendered prompt at the last one. Never log text cut with it: it holds the persona.
_BOUNDARY_MARKER = "<turn|>\n<|turn>user\n"
# Four tokens after the system text. The runner keeps a cache checkpoint at a prompt's end
# minus four tokens, so a prompt ending in these has one at the end of the system turn.
_BOUNDARY_PAD = "<|turn>" * 4

_MODELS_PATH = "/v1/models"
# Ollama's native (non-OpenAI) endpoints. These live at the host root, not under
# ``/v1``. ``/api/chat`` carries completions (its ``think`` flag is why, see the
# module docstring); the rest list installed models, see what is resident, pin a
# model loaded, and pull a new one (issue #226). A gateway proxy that only forwards
# ``/v1`` will not see these, so the base URL must reach a real Ollama.
_CHAT_PATH = "/api/chat"
_TAGS_PATH = "/api/tags"
_PS_PATH = "/api/ps"
_GENERATE_PATH = "/api/generate"
_PULL_PATH = "/api/pull"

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


class ModelNotResidentError(ModelBackendError):
    """The backend accepted a pin but did not keep the model resident.

    Usually a tag that is not pulled, or an ``*-mlx`` tag on an Ollama build too old
    to run the MLX engine. A ``ModelBackendError`` so every existing handler still
    catches it; its own type lets a caller tell this case from a rejected request.
    """


def _serialize_message(message: ModelMessage) -> dict[str, Any]:
    """Map a ModelMessage to Ollama's native ``/api/chat`` message shape.

    Native differs from the OpenAI shape, and feeding the OpenAI shape to
    ``/api/chat`` is rejected (HTTP 400): tool-call arguments are a JSON **object**,
    not a stringified JSON; an assistant tool-call turn carries an empty string
    content, not null; and a tool result is correlated by ``tool_name``, not a
    ``tool_call_id``.
    """
    out: dict[str, Any] = {"role": message.role, "content": message.content or ""}
    if message.tool_calls:
        out["tool_calls"] = [
            {"function": {"name": call.name, "arguments": call.arguments}}
            for call in message.tool_calls
        ]
    if message.role == "tool" and message.name is not None:
        out["tool_name"] = message.name
    return out


def _build_body(request: ModelRequest) -> dict[str, Any]:
    """Build the native ``/api/chat`` request body.

    ``think`` follows the request, defaulting to false. A false value is the point of
    the native endpoint: it keeps time-to-first-token in the voice budget by skipping
    Gemma 4's reasoning phase (docs/benchmarks/model-tiers.md). Sampling knobs move
    under ``options`` in the native schema.
    """
    options: dict[str, Any] = {"temperature": request.temperature, "top_p": request.top_p}
    if request.max_tokens is not None:
        options["num_predict"] = request.max_tokens
    if request.stop:
        options["stop"] = request.stop
    if request.seed is not None:
        options["seed"] = request.seed
    body: dict[str, Any] = {
        "model": request.model,
        "messages": [_serialize_message(m) for m in request.messages],
        "think": request.think,
        "stream": True,
        "options": options,
    }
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


def _usage_from_native(payload: dict[str, Any]) -> Usage:
    """Build a Usage from a native ``/api/chat`` final chunk.

    Native reports ``prompt_eval_count`` and ``eval_count`` (not an OpenAI ``usage``
    object); either may be absent on an error chunk, so both default to zero.
    """
    prompt = payload.get("prompt_eval_count") or 0
    completion = payload.get("eval_count") or 0
    return Usage(
        prompt_tokens=prompt,
        completion_tokens=completion,
        total_tokens=prompt + completion,
    )


# A prompt read this long and this slowly missed the runner's prompt cache. Both are
# needed: Ollama's MLX runner reports the whole prompt as ``prompt_eval_count`` even
# when it resumed from a cached snapshot, so only the time tells a cold read (about
# 20 s for 1,600 tokens on the mini) from a warm one (under 1 s).
_COLD_PROMPT_TOKENS = 500
_COLD_PROMPT_SECONDS = 3.0


def _log_cold_prompt(payload: dict[str, Any], model: str) -> None:
    """Warn when a final ``/api/chat`` chunk reports a cold read of a long prompt.

    Arguments:
        payload: The final (``done: true``) chunk.
        model: The tag the request ran on.
    """
    count = payload.get("prompt_eval_count")
    duration = payload.get("prompt_eval_duration")
    if not isinstance(count, int) or not isinstance(duration, int | float):
        return
    seconds = duration / 1e9
    if count > _COLD_PROMPT_TOKENS and seconds >= _COLD_PROMPT_SECONDS:
        logger.warning(
            "cold prompt on %s: prompt_eval_count=%d prompt_eval_duration=%.1f s "
            "(the prompt cache did not cover this prompt)",
            model,
            count,
            seconds,
        )


def is_resident(model: str, loaded: list[dict[str, Any]], digest: str | None = None) -> bool:
    """Whether ``model`` appears in the resident set from ``/api/ps``.

    Compared by exact name, tolerating Ollama's implicit ``:latest`` tag on either
    side so ``gemma4`` matches a resident ``gemma4:latest``. A precise, non-prefix
    compare so ``gemma4:26b`` is never treated as resident because ``gemma4:26b-mlx``
    happens to be loaded (they are different models, the exact case this guards).

    Ollama keys a loaded runner by its weights, so a second tag for weights already
    loaded can be listed under the first tag's name. When the requested tag's digest
    is known, a resident entry carrying that same digest counts too.

    Arguments:
        model: The requested tag.
        loaded: The ``/api/ps`` entries, each carrying a ``name`` and possibly a
            ``digest``.
        digest: The requested tag's digest from ``/api/tags``, or None when unknown.

    Returns:
        True if a resident model has the same tag, or the same known digest.
    """
    requested = model.removesuffix(":latest")
    for entry in loaded:
        name = entry.get("name")
        if name and str(name).removesuffix(":latest") == requested:
            return True
        if digest is not None and entry.get("digest") == digest:
            return True
    return False


def _finish_reason(done_reason: str | None, emitted_tool_call: bool) -> str:
    """Map a native ``done_reason`` to the ModelEvent finish reason.

    A tool-call turn wins regardless of the native reason (native reports ``stop``
    even when it emitted tool calls). ``stop`` and ``length`` pass through. A
    ``done: true`` chunk that omits ``done_reason`` (``None``) is still a clean
    completion, so it maps to ``stop``: a genuine mid-stream failure is reported
    through the native ``error`` field, not through a missing reason, so treating
    an absent reason as an error would abort a normal turn on builds that omit it.
    A non-null but unrecognized reason (for example ``content_filter``) is a real
    signal that the turn did not stop cleanly, so it is surfaced as an error rather
    than masked as a stop.
    """
    if emitted_tool_call:
        return "tool_calls"
    if done_reason == "length":
        return "length"
    if done_reason is None or done_reason == "stop":
        return "stop"
    return "error"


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
            path: The request path, for example ``/api/chat`` or ``/v1/models``.

        Returns:
            The absolute URL to request.
        """
        return f"{self._base_url}{path}"

    async def stream(self, request: ModelRequest) -> AsyncIterator[ModelEvent]:
        """Stream a completion over native ``/api/chat``.

        Thinking is off unless ``request.think`` is set; then reasoning arrives as
        ThinkingDelta events ahead of the reply text.

        Always terminates in exactly one Completed event. Any backend failure
        (non-2xx, transport error, malformed chunk, an ``error`` chunk, or a tool
        call missing its name or with non-object arguments) maps to
        Completed("error") rather than raising, so the agent loop's ordering
        contract holds. Native tool calls arrive as whole objects with their
        arguments already decoded, so unlike the OpenAI path there is no fragment
        reassembly.

        Arguments:
            request: The completion request.

        Yields:
            ThinkingDelta, TextDelta and ToolCallEmitted events, then one Completed.
        """
        usage = Usage()
        # A well-formed native stream ends with a ``done: true`` chunk. Its absence
        # (a clean EOF partway) is a truncated stream; defaulting to "stop" would
        # mask that, so it maps to Completed("error").
        saw_done = False
        emitted_tool_call = False
        finish_reason = "stop"
        synthetic_index = 0

        try:
            async with self._client.stream(
                "POST", self._url(_CHAT_PATH), json=_build_body(request)
            ) as resp:
                if resp.status_code >= 400:
                    await resp.aread()  # drain so the connection is reusable
                    yield Completed("error", usage)
                    return

                async for raw_line in resp.aiter_lines():
                    line = raw_line.strip()
                    if not line:
                        continue
                    data = json.loads(line)
                    # Ollama reports a mid-stream failure as an ``error`` field.
                    if data.get("error"):
                        yield Completed("error", _usage_from_native(data))
                        return

                    message = data.get("message") or {}
                    thinking = message.get("thinking")
                    if thinking:
                        yield ThinkingDelta(thinking)
                    content = message.get("content")
                    if content:
                        yield TextDelta(content)

                    for call in message.get("tool_calls") or []:
                        function = call.get("function") or {}
                        name = function.get("name")
                        arguments = function.get("arguments")
                        if not name or not isinstance(arguments, dict):
                            yield Completed("error", usage)
                            return
                        # Native usually supplies an id; synthesize a stable one when it
                        # does not, so the agent loop can still correlate the result.
                        call_id = call.get("id") or f"call_{synthetic_index}"
                        synthetic_index += 1
                        emitted_tool_call = True
                        yield ToolCallEmitted(ToolCall(id=call_id, name=name, arguments=arguments))

                    if data.get("done"):
                        saw_done = True
                        usage = _usage_from_native(data)
                        if not request.expect_cold:
                            _log_cold_prompt(data, request.model)
                        finish_reason = _finish_reason(data.get("done_reason"), emitted_tool_call)
                        if finish_reason == "error":
                            yield Completed("error", usage)
                            return
                        break
        except (httpx.HTTPError, json.JSONDecodeError):
            yield Completed("error", usage)
            return

        if not saw_done:
            yield Completed("error", usage)
            return

        yield Completed(finish_reason, usage)

    async def anchor_boundary(self, request: ModelRequest) -> None:
        """Warm the prompt cache with a checkpoint at the system/user boundary.

        Ollama's MLX runner keeps a cache checkpoint at a prompt's end minus four
        tokens, and does not merge it away when the next request extends past it. So
        this renders ``request`` through the chat template (``_debug_render_only``),
        cuts the text at the last system/user boundary, and sends it as one raw
        ``/api/generate`` request ending in four filler tokens. That costs one full
        read of the system turn, and a templated turn sent right after resumes from the
        checkpoint. The engine's memory trim can still remove the checkpoint, so a turn
        after a memory squeeze can land cold.

        The rendered text holds the persona and may hold owner data, so it is never
        logged and never put in an exception message.

        Arguments:
            request: The anchor's templated request, whose last message is the
                placeholder user turn. Its options and ``keep_alive`` carry over to
                the raw request, so the runner loads the same way.

        Raises:
            AnchorBoundaryUnsupportedError: If the render or raw call is refused with
                HTTP 400 (the backend does not take the option), or the render call is
                2xx but is not JSON, carries no rendered text, or has no boundary in it.
            ModelBackendError: If either call answers any other non-2xx status (a
                transient failure, so the caller must not fall back or spend its one
                warning; ``status_code`` is set and no body text is kept), or the raw
                stream carries an ``error`` chunk, is malformed, or ends without a
                ``done`` chunk.
            httpx.HTTPError: On a transport failure.
        """
        body = _build_body(request)
        render_body = {**body, "stream": False, "_debug_render_only": True}
        response = await self._client.post(self._url(_CHAT_PATH), json=render_body)
        if response.status_code == 400:
            raise AnchorBoundaryUnsupportedError("the render call was refused (HTTP 400)")
        if not response.is_success:
            raise ModelBackendError(
                f"the anchor render call failed (HTTP {response.status_code})",
                status_code=response.status_code,
            )
        try:
            payload = response.json()
        except ValueError:
            raise AnchorBoundaryUnsupportedError(
                "the render call did not answer with JSON"
            ) from None
        info = payload.get("_debug_info") if isinstance(payload, dict) else None
        rendered = info.get("rendered_template") if isinstance(info, dict) else None
        if not isinstance(rendered, str) or not rendered:
            raise AnchorBoundaryUnsupportedError("the render call returned no rendered prompt")
        index = rendered.rfind(_BOUNDARY_MARKER)
        if index < 0:
            raise AnchorBoundaryUnsupportedError("the rendered prompt has no system/user boundary")
        raw_body: dict[str, Any] = {
            "model": body["model"],
            "prompt": rendered[:index] + _BOUNDARY_PAD,
            "raw": True,
            "stream": True,
            "options": body["options"],
        }
        if "keep_alive" in body:
            raw_body["keep_alive"] = body["keep_alive"]
        saw_done = False
        async with self._client.stream("POST", self._url(_GENERATE_PATH), json=raw_body) as resp:
            if resp.status_code == 400:
                await resp.aread()
                raise AnchorBoundaryUnsupportedError("the raw request was refused (HTTP 400)")
            if resp.status_code >= 400:
                await resp.aread()
                raise ModelBackendError(
                    f"the anchor raw request failed (HTTP {resp.status_code})",
                    status_code=resp.status_code,
                )
            async for raw_line in resp.aiter_lines():
                line = raw_line.strip()
                if not line:
                    continue
                try:
                    data = json.loads(line)
                except json.JSONDecodeError:
                    raise ModelBackendError("the anchor stream was malformed") from None
                if not isinstance(data, dict):
                    raise ModelBackendError("the anchor stream was malformed")
                if data.get("error"):
                    raise ModelBackendError("the model backend failed the anchor")
                if data.get("done"):
                    saw_done = True
                    break
        if not saw_done:
            raise ModelBackendError("the anchor stream ended without a done chunk")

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
            One entry per installed model, each ``{"name", "size", "modified_at",
            "digest", "capabilities"}`` (missing fields normalized to None), so the app
            can render the picker, a switch can tell two tags for the same weights
            apart, and a model that cannot chat (``capabilities`` without
            ``completion``, such as an embedding model) can be kept out of the picker.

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
                "digest": entry.get("digest"),
                "capabilities": entry.get("capabilities"),
            }
            for entry in models
            if entry.get("name")
        ]

    async def loaded_models(self) -> list[dict[str, Any]]:
        """List resident models via Ollama's native ``/api/ps`` (issue #226).

        Returns:
            One entry per loaded model, each ``{"name", "size_vram", "expires_at",
            "digest"}`` (the ``expires_at`` is Ollama's ``UNTIL``), so the app can
            show which models are warm and until when, and a residency check can
            match an alias of the same weights.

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
                "digest": entry.get("digest"),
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
        loaded = await self.loaded_models()
        if not is_resident(model, loaded) and not is_resident(
            model, loaded, await self.digest_of(model)
        ):
            raise ModelNotResidentError(
                f"'{model}' did not become resident after pinning; check the model is "
                "pulled, and that an '*-mlx' tag is on an MLX-capable Ollama build.",
                status_code=502,
            )

    async def digest_of(self, model: str) -> str | None:
        """Look up a tag's weights digest in ``/api/tags``.

        Arguments:
            model: The backend tag; a bare name matches its ``:latest`` entry.

        Returns:
            The digest, or None when the tag is not listed, carries none, or the
            listing cannot be read.
        """
        try:
            installed = await self.list_models()
        except ModelBackendError:
            return None
        wanted = canonical_tag(model)
        for entry in installed:
            if canonical_tag(str(entry["name"])) == wanted:
                return entry.get("digest") or None
        return None

    async def unload(self, model: str) -> None:
        """Release a model from memory via ``/api/generate`` with ``keep_alive: 0``.

        The counterpart of :meth:`pin`: a pinned model is held resident forever, so
        switching models would otherwise leave the old one resident beside the new
        one. Posting a generate with no prompt and ``keep_alive: 0`` asks Ollama to
        unload it now.

        Arguments:
            model: The backend tag to unload.

        Raises:
            ModelBackendError: If the backend rejects the request or is unreachable.
        """
        try:
            response = await self._client.post(
                self._url(_GENERATE_PATH),
                json={"model": model, "keep_alive": 0, "stream": False},
            )
        except httpx.HTTPError as exc:
            raise ModelBackendError(f"cannot reach the model backend: {exc}") from exc
        if response.status_code >= 400:
            raise ModelBackendError(
                f"backend rejected unload of '{model}' (HTTP {response.status_code})",
                status_code=response.status_code,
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
