# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Shared helpers for tests that drive a fused voice turn (audio.md section 7)."""

from __future__ import annotations

import asyncio
import json

import httpx


def parse_sse(text: str) -> list[tuple[str, object]]:
    """Parse an SSE body into a list of (event, data) pairs.

    ``data: [DONE]`` is surfaced as the pair ``("", "[DONE]")`` so a test can
    assert the terminal sentinel is present and last.
    """
    events: list[tuple[str, object]] = []
    event_name = ""
    for block in text.strip().split("\n\n"):
        if not block.strip():
            continue
        event_name = ""
        data = ""
        for line in block.splitlines():
            if line.startswith("event:"):
                event_name = line[len("event:") :].strip()
            elif line.startswith("data:"):
                data = line[len("data:") :].strip()
        if data == "[DONE]":
            events.append(("", "[DONE]"))
        else:
            events.append((event_name, json.loads(data)))
    return events


async def run_turn(
    client: httpx.AsyncClient,
    turn_id: str,
    *,
    query: str = "",
    uplink: bytes = b"ogg-opus-uplink",
    extra_headers: dict[str, str] | None = None,
) -> tuple[httpx.Response, bytes, list[tuple[str, object]]]:
    """Drive one full voice turn: the audio GET and the drive POST concurrently.

    Returns the POST response, the concatenated downlink audio bytes, and the
    parsed SSE events. The two requests run as concurrent tasks, mirroring the two
    real connections the phone opens (audio.md section 7): the GET registers the
    downlink and blocks on the turn's channel while the POST drives STT, the LLM,
    and TTS, pushing synthesized audio into that channel.

    They must be concurrent rather than sequential because httpx's ASGITransport
    buffers each response in full before returning it, so awaiting the GET first
    would block before the POST could ever drive the channel. The client-minted
    turn id correlates them regardless of which task the loop runs first.
    """
    audio_url = f"/v1/voice/turn/{turn_id}/audio"
    sse_url = f"/v1/voice/turn?turn_id={turn_id}{query}"
    headers = {"X-Sotto-Contract": "1"}

    async def get_audio() -> httpx.Response:
        return await client.get(audio_url, headers={**headers, "Accept": "audio/ogg"})

    async def drive() -> httpx.Response:
        return await client.post(
            sse_url,
            content=uplink,
            headers={
                **headers,
                "Content-Type": "audio/ogg; codecs=opus",
                **(extra_headers or {}),
            },
        )

    audio_task = asyncio.create_task(get_audio())
    post_resp = await drive()
    audio_resp = await audio_task

    assert audio_resp.status_code == 200
    return post_resp, audio_resp.content, parse_sse(post_resp.text)
