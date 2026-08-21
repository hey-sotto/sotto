# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Model surfaces the eval harness runs a task against (#379).

A "surface" is a way of putting a ModelRequest to the model backend and getting
a normalized result back. Two surfaces exist:

- NativeChatSurface: talks Ollama's native ``/api/chat`` directly, with the
  ``think`` flag as an explicit parameter per call. This is what makes the
  think-mode A/B possible, since the production client hardcodes ``think:
  false`` (see the "LLM backend streams over Ollama's native /api/chat"
  gotcha in CLAUDE.md). It reuses ``_build_body`` from the production Ollama
  backend so the request shape (messages, tools, options) never drifts from
  what the agent loop actually sends, and only overrides ``think``.
- ProductionSurface: wraps the real ``OllamaModelClient`` so the eval harness
  can also exercise the exact code path production traffic takes, for
  equivalence checks. Thinking is always off on this surface, matching
  production; requesting ``think="on"`` against it is a caller error.
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Protocol

import httpx

from ..model.backends.ollama import OllamaModelClient, _build_body
from ..model.types import Completed, TextDelta, ToolCallEmitted
from .latency import first_closed_sentence_index
from .types import LatencySample, ThinkMode

if TYPE_CHECKING:
    from ..model.types import ModelRequest


@dataclass(slots=True)
class SurfaceOutput:
    """The normalized result of running one ModelRequest against a surface.

    Arguments:
        content: The concatenated text content of the reply.
        tool_calls: Tool calls emitted during the turn, each as
            ``{"name": ..., "arguments": {...}}``.
        latency: The turn's latency measurements.
        finish_reason: Why generation stopped.
    """

    content: str
    tool_calls: list[dict]
    latency: LatencySample
    finish_reason: str


class ModelSurface(Protocol):
    """A way of putting a ModelRequest to a model backend for evaluation."""

    async def generate(self, request: ModelRequest, *, think: ThinkMode) -> SurfaceOutput:
        """Run one request against the surface and return a normalized result.

        Arguments:
            request: The assembled model request.
            think: Whether reasoning should be requested for this turn.

        Returns:
            The normalized SurfaceOutput.
        """
        ...


class NativeChatSurface:
    """Runs a ModelRequest against Ollama's native ``/api/chat``, think toggled per call."""

    def __init__(
        self,
        base_url: str,
        *,
        api_key: str = "",
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        """Initialize the surface.

        Arguments:
            base_url: Base URL of the Ollama-compatible backend.
            api_key: Optional bearer token sent as ``Authorization: Bearer``.
            http_client: Optional injected client, used by tests. When omitted
                a client is created and owned by this instance.
        """
        self._base = base_url.rstrip("/")
        self._own = http_client is None
        self._client = http_client or httpx.AsyncClient(timeout=httpx.Timeout(600.0, connect=10.0))
        self._headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}

    async def generate(self, request: ModelRequest, *, think: ThinkMode) -> SurfaceOutput:
        """Stream one request over native ``/api/chat`` with an explicit think flag.

        Arguments:
            request: The assembled model request.
            think: Whether reasoning should be requested for this turn.

        Returns:
            The normalized SurfaceOutput, including reasoning-onset latency
            when thinking is on.
        """
        body = _build_body(request)
        # Ollama's native `think` is a boolean for most models (off/on), and a level
        # string for models that expose graded reasoning (for example "high"). Map the
        # two binary modes to the boolean and pass any graded level through verbatim, so
        # a thinking-effort sweep can drive a model at its own reasoning strengths.
        if think == "off":
            body["think"] = False
        elif think == "on":
            body["think"] = True
        else:
            body["think"] = think

        start = time.perf_counter()
        content_parts: list[str] = []
        tool_calls: list[dict] = []
        finish = "stop"
        n_content_tokens = 0
        content_start: float | None = None

        first_token_ms: float | None = None
        first_content_ms: float | None = None
        reasoning_onset_ms: float | None = None
        first_closed_sentence_ms: float | None = None
        first_tool_call_ms: float | None = None

        async with self._client.stream(
            "POST", f"{self._base}/api/chat", json=body, headers=self._headers
        ) as resp:
            resp.raise_for_status()
            async for line in resp.aiter_lines():
                if not line.strip():
                    continue
                now = (time.perf_counter() - start) * 1000.0
                obj = json.loads(line)
                # Ollama reports a mid-stream engine failure as an ``error`` field, not
                # an HTTP status. Surface it honestly as a failed turn instead of reading
                # it as an empty (silently-failing) reply.
                if obj.get("error"):
                    finish = "error"
                    break
                msg = obj.get("message") or {}

                reasoning = msg.get("thinking") or msg.get("reasoning")
                if reasoning and reasoning_onset_ms is None:
                    reasoning_onset_ms = now
                    if first_token_ms is None:
                        first_token_ms = now

                piece = msg.get("content") or ""
                if piece:
                    if first_content_ms is None:
                        first_content_ms = now
                        content_start = time.perf_counter()
                    if first_token_ms is None:
                        first_token_ms = now
                    content_parts.append(piece)
                    n_content_tokens += 1
                    joined = "".join(content_parts)
                    if (
                        first_closed_sentence_ms is None
                        and first_closed_sentence_index(joined) is not None
                    ):
                        first_closed_sentence_ms = now

                for call in msg.get("tool_calls") or []:
                    fn = call.get("function") or {}
                    if first_tool_call_ms is None:
                        first_tool_call_ms = now
                        if first_token_ms is None:
                            first_token_ms = now
                    args = fn.get("arguments")
                    if isinstance(args, str):
                        try:
                            args = json.loads(args)
                        except json.JSONDecodeError:
                            args = {}
                    tool_calls.append({"name": fn.get("name", ""), "arguments": args or {}})

                if obj.get("done"):
                    finish = "tool_calls" if tool_calls else obj.get("done_reason", "stop")

        total_wall_ms = (time.perf_counter() - start) * 1000.0
        tokens_per_sec: float | None = None
        if content_start is not None and n_content_tokens:
            span = time.perf_counter() - content_start
            if span > 0:
                tokens_per_sec = n_content_tokens / span

        latency = LatencySample(
            first_token_ms=first_token_ms,
            first_content_ms=first_content_ms,
            reasoning_onset_ms=reasoning_onset_ms,
            first_closed_sentence_ms=first_closed_sentence_ms,
            first_tool_call_ms=first_tool_call_ms,
            total_wall_ms=total_wall_ms,
            tokens_per_sec=tokens_per_sec,
        )
        return SurfaceOutput(
            content="".join(content_parts),
            tool_calls=tool_calls,
            latency=latency,
            finish_reason=finish,
        )

    async def aclose(self) -> None:
        """Close the owned HTTP client, if this surface created one."""
        if self._own:
            await self._client.aclose()


@dataclass(slots=True)
class ProductionSurface:
    """Runs a ModelRequest through the real OllamaModelClient (thinking always off).

    Used for equivalence checks between the eval harness's native-path
    measurements and what production traffic actually experiences.

    Arguments:
        client: The production OllamaModelClient to drive.
    """

    client: OllamaModelClient
    _own: bool = field(default=False, repr=False)

    async def generate(self, request: ModelRequest, *, think: ThinkMode) -> SurfaceOutput:
        """Stream one request through the production client.

        Arguments:
            request: The assembled model request.
            think: Must be "off". Production always runs with thinking
                disabled (see the Ollama backend's ``_build_body``), so any
                other posture (``"on"`` or a graded level) is a caller error.

        Returns:
            The normalized SurfaceOutput. ``latency.reasoning_onset_ms`` is
            always None, since production emits no reasoning tokens.

        Raises:
            ValueError: If ``think`` is anything other than "off".
        """
        if think != "off":
            raise ValueError(
                f"ProductionSurface always runs with thinking off; think={think!r} is not supported"
            )

        start = time.perf_counter()
        content_parts: list[str] = []
        tool_calls: list[dict] = []
        finish = "stop"
        n_content_tokens = 0
        content_start: float | None = None

        first_token_ms: float | None = None
        first_content_ms: float | None = None
        first_closed_sentence_ms: float | None = None
        first_tool_call_ms: float | None = None

        async for event in self.client.stream(request):
            now = (time.perf_counter() - start) * 1000.0
            if isinstance(event, TextDelta):
                if first_content_ms is None:
                    first_content_ms = now
                    content_start = time.perf_counter()
                if first_token_ms is None:
                    first_token_ms = now
                content_parts.append(event.text)
                n_content_tokens += 1
                joined = "".join(content_parts)
                if (
                    first_closed_sentence_ms is None
                    and first_closed_sentence_index(joined) is not None
                ):
                    first_closed_sentence_ms = now
            elif isinstance(event, ToolCallEmitted):
                if first_tool_call_ms is None:
                    first_tool_call_ms = now
                    if first_token_ms is None:
                        first_token_ms = now
                tool_calls.append({"name": event.call.name, "arguments": event.call.arguments})
            elif isinstance(event, Completed):
                finish = event.finish_reason

        total_wall_ms = (time.perf_counter() - start) * 1000.0
        tokens_per_sec: float | None = None
        if content_start is not None and n_content_tokens:
            span = time.perf_counter() - content_start
            if span > 0:
                tokens_per_sec = n_content_tokens / span

        latency = LatencySample(
            first_token_ms=first_token_ms,
            first_content_ms=first_content_ms,
            reasoning_onset_ms=None,
            first_closed_sentence_ms=first_closed_sentence_ms,
            first_tool_call_ms=first_tool_call_ms,
            total_wall_ms=total_wall_ms,
            tokens_per_sec=tokens_per_sec,
        )
        return SurfaceOutput(
            content="".join(content_parts),
            tool_calls=tool_calls,
            latency=latency,
            finish_reason=finish,
        )
