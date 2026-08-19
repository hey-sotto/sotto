# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Tests for the native /api/chat and production model surfaces (#379)."""

import json

import httpx

from orchestrator.eval.fidelity import build_request
from orchestrator.eval.surfaces import NativeChatSurface
from orchestrator.eval.types import EvalTask


def _ndjson(*objs):
    return "".join(json.dumps(o) + "\n" for o in objs)


def _handler(body_lines):
    def handle(request: httpx.Request):
        return httpx.Response(200, content=_ndjson(*body_lines))

    return httpx.MockTransport(handle)


async def test_native_surface_records_content_and_reasoning_onset():
    lines = [
        {"message": {"role": "assistant", "thinking": "hmm"}},
        {"message": {"role": "assistant", "content": "Paris."}},
        {"done": True, "prompt_eval_count": 5, "eval_count": 2},
    ]
    client = httpx.AsyncClient(transport=_handler(lines))
    surface = NativeChatSurface("http://x", http_client=client)
    task = EvalTask(
        dimension="single_step", task_id="cap", channel="text", user_message="capital of France?"
    )
    req = build_request(task, model="m")
    out = await surface.generate(req, think="on")
    assert out.content == "Paris."
    assert out.latency.reasoning_onset_ms is not None
    assert out.latency.first_content_ms is not None
    assert out.latency.reasoning_onset_ms <= out.latency.first_content_ms


async def test_native_surface_surfaces_error_chunk_as_failed_turn():
    # A mid-stream native `error` field is a real engine failure (not an HTTP status
    # and not an empty reply), so the surface must mark the turn failed rather than
    # scoring the empty reply as a model failure.
    lines = [
        {"message": {"role": "assistant", "content": "par"}},
        {"error": "model runner has crashed"},
    ]
    client = httpx.AsyncClient(transport=_handler(lines))
    surface = NativeChatSurface("http://x", http_client=client)
    task = EvalTask(
        dimension="single_step", task_id="cap", channel="text", user_message="capital of France?"
    )
    out = await surface.generate(build_request(task, model="m"), think="off")
    assert out.finish_reason == "error"


async def test_native_surface_captures_tool_calls():
    lines = [
        {
            "message": {
                "role": "assistant",
                "tool_calls": [
                    {"function": {"name": "set_timer", "arguments": {"duration_seconds": 600}}}
                ],
            }
        },
        {"done": True},
    ]
    client = httpx.AsyncClient(transport=_handler(lines))
    surface = NativeChatSurface("http://x", http_client=client)
    task = EvalTask(
        dimension="tool",
        task_id="timer",
        channel="text",
        user_message="10 min timer",
        enabled_tools=("set_timer",),
    )
    out = await surface.generate(build_request(task, model="m"), think="off")
    assert out.tool_calls == [{"name": "set_timer", "arguments": {"duration_seconds": 600}}]


async def test_native_surface_sends_think_flag_in_body():
    captured = {}

    def handle(request: httpx.Request):
        captured.update(json.loads(request.content))
        return httpx.Response(200, content=_ndjson({"done": True}))

    client = httpx.AsyncClient(transport=httpx.MockTransport(handle))
    surface = NativeChatSurface("http://x", http_client=client)
    task = EvalTask(dimension="single_step", task_id="x", channel="text", user_message="hi")
    await surface.generate(build_request(task, model="m"), think="on")
    assert captured["think"] is True
    assert captured["stream"] is True
