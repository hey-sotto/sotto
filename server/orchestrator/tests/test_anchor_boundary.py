# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors

"""Tests for the one-request prompt-cache anchor (docs/specs/agent-loop.md section 7.3).

The anchor renders the chat prompt, cuts it at the system/user boundary, and sends one
raw request whose end minus four tokens is the end of the system turn. No test here
touches a real Ollama.
"""

# ruff: noqa: C408

from __future__ import annotations

import json
import logging
import traceback
from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest

from orchestrator import prompt_anchor
from orchestrator.model.backends.ollama import ModelBackendError, OllamaModelClient
from orchestrator.model.testing import FakeModelClient
from orchestrator.model.types import (
    AnchorBoundaryUnsupportedError,
    Completed,
    ModelEvent,
    ModelMessage,
    ModelRequest,
)
from orchestrator.schemas import Usage

SENTINEL = "SENTINEL-persona-and-owner-data-7f3a"
MARKER = "<turn|>\n<|turn>user\n"
PAD = "<|turn>" * 4


def _render(system: str, user: str = "a") -> str:
    return f"<bos><|turn>system\n{system}{MARKER}{user}<turn|>\n<|turn>model\n"


def _request(system: str = f"be brief {SENTINEL}") -> ModelRequest:
    return ModelRequest(
        model="m:tag",
        messages=[
            ModelMessage(role="system", content=system),
            ModelMessage(role="user", content="a"),
        ],
        tools=[],
        max_tokens=1,
        expect_cold=True,
    )


class _Backend:
    """A mock Ollama that records requests and answers render and raw calls."""

    def __init__(
        self,
        *,
        render: httpx.Response | None = None,
        raw: httpx.Response | None = None,
        system: str = f"be brief {SENTINEL}",
    ) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self._render = render or httpx.Response(
            200, json={"_debug_info": {"rendered_template": _render(system)}}
        )
        self._raw = raw or httpx.Response(
            200, content=b'{"response":"","done":true,"done_reason":"length"}\n'
        )

    def handler(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        self.calls.append((request.url.path, body))
        if request.url.path == "/api/chat" and not body.get("_debug_render_only"):
            return httpx.Response(
                200, content=b'{"message":{"content":""},"done":true,"done_reason":"length"}\n'
            )
        return self._render if request.url.path == "/api/chat" else self._raw

    def client(self) -> OllamaModelClient:
        http = httpx.AsyncClient(transport=httpx.MockTransport(self.handler), base_url="http://t")
        return OllamaModelClient("http://t", http_client=http)


async def test_one_render_call_and_one_raw_call_cut_at_the_last_marker() -> None:
    system = f"persona {MARKER}inside the system text {SENTINEL}"
    backend = _Backend(system=system)
    await backend.client().anchor_boundary(_request(system))
    assert [path for path, _ in backend.calls] == ["/api/chat", "/api/generate"]
    render_body = backend.calls[0][1]
    assert render_body["_debug_render_only"] is True
    assert render_body["stream"] is False
    raw_body = backend.calls[1][1]
    rendered = _render(system)
    assert raw_body["prompt"] == rendered[: rendered.rfind(MARKER)] + PAD
    assert raw_body["prompt"].count(MARKER) == 1  # the one inside the system text stays
    assert raw_body["raw"] is True
    assert raw_body["stream"] is True


async def test_raw_and_templated_requests_carry_identical_load_options() -> None:
    backend = _Backend()
    request = _request()
    await backend.client().anchor_boundary(request)
    chat, raw = backend.calls[0][1], backend.calls[1][1]
    assert raw["options"] == chat["options"]
    assert raw["model"] == chat["model"] == "m:tag"
    assert "keep_alive" not in raw  # the chat body has none
    assert "keep_alive" not in chat


async def test_keep_alive_is_carried_when_the_chat_body_has_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from orchestrator.model.backends import ollama

    real = ollama._build_body

    def with_keep_alive(request: ModelRequest) -> dict[str, Any]:
        return {**real(request), "keep_alive": -1}

    monkeypatch.setattr(ollama, "_build_body", with_keep_alive)
    backend = _Backend()
    await backend.client().anchor_boundary(_request())
    assert backend.calls[0][1]["keep_alive"] == backend.calls[1][1]["keep_alive"] == -1


_UNSUPPORTED = {
    "render 400": dict(render=httpx.Response(400, text=f"nope {SENTINEL}")),
    "render not json": dict(render=httpx.Response(200, text=f"<html>{SENTINEL}")),
    "render no text": dict(render=httpx.Response(200, json={"_debug_info": {}})),
    "render empty text": dict(
        render=httpx.Response(200, json={"_debug_info": {"rendered_template": ""}})
    ),
    "no marker": dict(
        render=httpx.Response(200, json={"_debug_info": {"rendered_template": f"x {SENTINEL}"}})
    ),
    "raw 400": dict(raw=httpx.Response(400, text=f"raw refused {SENTINEL}")),
}

# Causes raised inside an ``except`` block, which need ``from None`` to hide the context.
_RAISED_IN_EXCEPT = {"render not json", "garbage chunk"}

_BACKEND_ERRORS = {
    "error chunk": dict(
        raw=httpx.Response(200, content=json.dumps({"error": f"bad {SENTINEL}"}).encode() + b"\n")
    ),
    "no done": dict(raw=httpx.Response(200, content=b'{"response":"","done":false}\n')),
    "garbage chunk": dict(raw=httpx.Response(200, content=f"{SENTINEL}\n".encode())),
    "render 404": dict(render=httpx.Response(404, text=f"nope {SENTINEL}")),
    "render 503": dict(render=httpx.Response(503, text=f"busy {SENTINEL}")),
    "raw 404": dict(raw=httpx.Response(404, text=f"gone {SENTINEL}")),
    "raw 500": dict(raw=httpx.Response(500, text=f"boom {SENTINEL}")),
    "raw 503": dict(raw=httpx.Response(503, text=f"busy {SENTINEL}")),
}


def _trace(exc: BaseException) -> str:
    return "".join(traceback.format_exception(exc))


@pytest.mark.parametrize("case", list(_UNSUPPORTED))
async def test_unsupported_cases_raise_without_leaking_content(
    case: str, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    backend = _Backend(**_UNSUPPORTED[case])
    with pytest.raises(AnchorBoundaryUnsupportedError) as caught:
        await backend.client().anchor_boundary(_request())
    assert SENTINEL not in str(caught.value)
    assert SENTINEL not in repr(caught.value)
    assert caught.value.reason
    assert caught.value.__cause__ is None
    if case in _RAISED_IN_EXCEPT:
        assert caught.value.__suppress_context__ is True
    assert SENTINEL not in _trace(caught.value)
    assert SENTINEL not in caplog.text


@pytest.mark.parametrize("case", list(_BACKEND_ERRORS))
async def test_a_failed_raw_stream_raises_a_backend_error_without_leaking(
    case: str, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    backend = _Backend(**_BACKEND_ERRORS[case])
    with pytest.raises(ModelBackendError) as caught:
        await backend.client().anchor_boundary(_request())
    assert not isinstance(caught.value, AnchorBoundaryUnsupportedError)
    assert SENTINEL not in str(caught.value)
    assert caught.value.__cause__ is None
    if case in _RAISED_IN_EXCEPT:
        assert caught.value.__suppress_context__ is True
    assert SENTINEL not in _trace(caught.value)
    assert SENTINEL not in caplog.text
    if "404" in case or "50" in case:
        code = int(case.split()[-1])
        assert caught.value.status_code == code
        assert str(code) in str(caught.value)


async def test_transport_errors_propagate() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("down")

    http = httpx.AsyncClient(transport=httpx.MockTransport(handler), base_url="http://t")
    with pytest.raises(httpx.ConnectError):
        await OllamaModelClient("http://t", http_client=http).anchor_boundary(_request())


# prompt_anchor.anchor_prompt_cache


class _Recording(FakeModelClient):
    def __init__(self) -> None:
        super().__init__()
        self.requests: list[ModelRequest] = []

    async def stream(self, request: ModelRequest) -> AsyncIterator[ModelEvent]:
        self.requests.append(request)
        yield Completed("stop", Usage())


class _BoundaryClient(_Recording):
    def __init__(self, *, raises: Exception | None = None) -> None:
        super().__init__()
        self.boundary: list[ModelRequest] = []
        self.raises = raises

    async def anchor_boundary(self, request: ModelRequest) -> None:
        self.boundary.append(request)
        if self.raises is not None:
            raise self.raises


@pytest.fixture(autouse=True)
def _reset_warning(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(prompt_anchor, "_warned_unsupported", False, raising=False)


def _ctx_and_assembler(instructions: str | None = None) -> tuple[Any, Any]:
    from orchestrator.agent import _DEFAULT_ASSEMBLER
    from orchestrator.model.types import TurnContext

    return TurnContext(
        chat_id=None,
        project_id=None,
        history=[],
        enabled_tools=[],
        disabled_tools=[],
        project_instructions=instructions,
    ), _DEFAULT_ASSEMBLER


async def test_a_client_with_anchor_boundary_gets_one_call_and_no_stream() -> None:
    client = _BoundaryClient()
    ctx, assembler = _ctx_and_assembler()
    await prompt_anchor.anchor_prompt_cache(client, "m:tag", ctx, assembler=assembler)
    assert len(client.boundary) == 1
    request = client.boundary[0]
    assert request.messages[-1] == ModelMessage(role="user", content="a")
    assert request.max_tokens == 1
    assert request.expect_cold is True
    assert client.requests == []


async def test_an_unsupported_client_falls_back_to_two_requests_and_warns_once(
    caplog: pytest.LogCaptureFixture,
) -> None:
    client = _BoundaryClient(raises=AnchorBoundaryUnsupportedError("the render call was refused"))
    ctx, assembler = _ctx_and_assembler()
    with caplog.at_level(logging.DEBUG):
        await prompt_anchor.anchor_prompt_cache(client, "m:tag", ctx, assembler=assembler)
        await prompt_anchor.anchor_prompt_cache(client, "m:tag", ctx, assembler=assembler)
    assert len(client.boundary) == 2
    assert [r.messages[-1].content for r in client.requests] == ["a", "b", "a", "b"]
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1
    assert "the render call was refused" in warnings[0].getMessage()


async def test_a_client_without_the_method_sends_two_requests_silently(
    caplog: pytest.LogCaptureFixture,
) -> None:
    client = _Recording()
    ctx, assembler = _ctx_and_assembler()
    with caplog.at_level(logging.DEBUG):
        await prompt_anchor.anchor_prompt_cache(client, "m:tag", ctx, assembler=assembler)
    assert [r.messages[-1].content for r in client.requests] == ["a", "b"]
    assert not [r for r in caplog.records if r.levelno >= logging.WARNING]


# A transient failure is not "unsupported": it must not fall back or spend the warning.


@pytest.mark.parametrize("case", ["render 404", "render 503", "raw 404", "raw 500", "raw 503"])
async def test_a_transient_failure_does_not_fall_back_or_warn(
    case: str, caplog: pytest.LogCaptureFixture
) -> None:
    backend = _Backend(**_BACKEND_ERRORS[case])
    ctx, assembler = _ctx_and_assembler()
    with caplog.at_level(logging.DEBUG), pytest.raises(ModelBackendError):
        await prompt_anchor.anchor_prompt_cache(backend.client(), "m:tag", ctx, assembler=assembler)
    assert not [r for r in caplog.records if r.levelno >= logging.WARNING]
    assert prompt_anchor._warned_unsupported is False
    assert not any(
        path == "/api/chat" and not body.get("_debug_render_only") for path, body in backend.calls
    )


@pytest.mark.parametrize("case", list(_UNSUPPORTED))
async def test_the_fallback_through_the_real_client_sends_two_requests(
    case: str, caplog: pytest.LogCaptureFixture
) -> None:
    backend = _Backend(**_UNSUPPORTED[case])
    ctx, assembler = _ctx_and_assembler()
    with caplog.at_level(logging.DEBUG):
        await prompt_anchor.anchor_prompt_cache(backend.client(), "m:tag", ctx, assembler=assembler)
        await prompt_anchor.anchor_prompt_cache(backend.client(), "m:tag", ctx, assembler=assembler)
    templated = [
        body["messages"][-1]["content"]
        for path, body in backend.calls
        if path == "/api/chat" and not body.get("_debug_render_only")
    ]
    assert templated == ["a", "b", "a", "b"]
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1
    # Every later fallback leaves a debug line with the reason.
    debug = [
        r for r in caplog.records if r.levelno == logging.DEBUG and "unsupported" in r.getMessage()
    ]
    assert len(debug) == 1
    assert SENTINEL not in caplog.text


# main.anchor_prompt_cache logs failures with their traceback: none may carry owner text.

_ALL_FAILURES = {**_UNSUPPORTED, **_BACKEND_ERRORS, "transport": {}}


@pytest.mark.parametrize("case", list(_ALL_FAILURES))
async def test_main_anchor_logs_no_prompt_text_on_any_failure(
    case: str, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    from orchestrator import main

    ctx, assembler = _ctx_and_assembler(instructions=SENTINEL)
    system, _ = assembler.build_system(ctx, model="m:tag")
    assert SENTINEL in (system.content or "")  # the owner text really is in the prompt
    monkeypatch.setattr(main, "selected_model", lambda: "m:tag")
    monkeypatch.setattr(main, "_store_locked", lambda: False)
    monkeypatch.setattr(main, "_anchor_context", lambda: ctx)
    if case == "transport":

        def handler(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("down")

        http = httpx.AsyncClient(transport=httpx.MockTransport(handler), base_url="http://t")
        client = OllamaModelClient("http://t", http_client=http)
    else:
        client = _Backend(**_ALL_FAILURES[case]).client()
    with caplog.at_level(logging.DEBUG):
        await main.anchor_prompt_cache(client, "m:tag", quiet=True)
    for record in caplog.records:
        assert SENTINEL not in record.getMessage()
        if record.exc_info:
            assert SENTINEL not in _trace(record.exc_info[1])
    assert SENTINEL not in caplog.text
