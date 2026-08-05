#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Deterministic service stand-in for the Phase 5 golden-path E2E (issue #89).

The golden-path bring-up in .github/workflows/golden-path-phase5.yml must run on a
stock CI runner with no GPU, no Neural Engine, and no pullable model weights, yet
still exercise a real text turn end to end through the orchestrator (docs/specs/
testing.md sections 1 and 8). The three backends that would otherwise need a model
or a GPU (the Ollama model engine and the two speech services) are replaced by this
one tiny stand-in, selected per container by STANDIN_ROLE.

It is intentionally stdlib only, so the image builds in seconds and adds no
dependency to resolve. It is a test fixture, never a production image: the real
service images are built and validated by docker-images.yml, and the real full
install on each deploy path is test:hardware.

Roles:
    model: the Ollama surface the orchestrator dials (config-and-secrets section 4.1).
        GET /v1/models answers 200 so /health/ready reports ready; POST /api/chat
        streams a fixed native NDJSON completion so a real turn completes (the
        orchestrator uses the native endpoint for its think flag, agent-loop.md 4.1).
        POST /v1/chat/completions still streams the OpenAI SSE form for any
        OpenAI-path client (api.md section 6).
    tts, stt: the speech services. They only need to come up and answer /health so
        docker compose up --wait gates the whole topology.

Every role answers GET /health with 200 so the compose healthchecks pass.
"""

from __future__ import annotations

import json
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

# The role this container plays, and the port it binds. Both come from the compose
# override so one image serves all three stand-in services.
ROLE = os.environ.get("STANDIN_ROLE", "model")
PORT = int(os.environ.get("STANDIN_PORT", "11434"))

# The fixed reply the model role streams back. Deterministic so the golden-path
# assertion on the turn is stable; the content is irrelevant to the model engine.
REPLY = "SOTTO golden path ok."

# A stable id echoed on every chunk of the one streamed response, as the OpenAI
# SSE contract requires (api.md section 6, framing rule 7).
COMPLETION_ID = "chatcmpl-standin-phase5"


def _completion_chunk(delta: dict[str, object], finish_reason: str | None) -> str:
    """Render one chat.completion.chunk as an SSE data line (api.md section 6).

    Arguments:
        delta: The incremental message fields for this chunk (for example the
            opening ``{"role": "assistant"}``, a ``{"content": ...}`` fragment, or
            an empty ``{}`` on the terminal stop chunk).
        finish_reason: The OpenAI finish reason (``"stop"`` on the last chunk),
            or None while the stream is still producing content.

    Returns:
        The chunk serialized as one ``data: {...}\\n\\n`` server-sent-events line.
    """
    payload = {
        "id": COMPLETION_ID,
        "object": "chat.completion.chunk",
        "created": 0,
        "model": "stand-in",
        "choices": [{"index": 0, "delta": delta, "finish_reason": finish_reason}],
    }
    return f"data: {json.dumps(payload)}\n\n"


class Handler(BaseHTTPRequestHandler):
    """Answers only the handful of paths the orchestrator dials for each role."""

    # Silence the default one-line-per-request logging so CI output stays readable.
    def log_message(self, *_args: object) -> None:  # noqa: D102
        return

    def _send(self, status: int, body: bytes, content_type: str) -> None:
        """Write a complete HTTP response with an explicit Content-Length.

        Arguments:
            status: The HTTP status code to return.
            body: The raw response body bytes.
            content_type: The value for the Content-Type header.
        """
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _send_json(self, status: int, payload: dict[str, object]) -> None:
        """Serialize a payload to JSON and send it as the HTTP response.

        Arguments:
            status: The HTTP status code to return.
            payload: The object to encode as the JSON response body.
        """
        self._send(status, json.dumps(payload).encode(), "application/json")

    def do_GET(self) -> None:  # noqa: N802 (http.server naming)
        if self.path == "/health":
            self._send_json(200, {"status": "ok", "role": ROLE})
            return
        if ROLE == "model" and self.path.rstrip("/") == "/v1/models":
            # Readiness probe: the OllamaModelClient.health() call (main.py
            # /health/ready) only checks that this returns 200.
            self._send_json(
                200, {"object": "list", "data": [{"id": "stand-in", "object": "model"}]}
            )
            return
        self._send_json(404, {"error": "not found"})

    def do_POST(self) -> None:  # noqa: N802 (http.server naming)
        if ROLE == "model" and self.path.rstrip("/") in (
            "/api/chat",
            "/v1/chat/completions",
        ):
            # Drain the request body so the client's write always completes.
            length = int(self.headers.get("Content-Length", "0") or "0")
            if length:
                self.rfile.read(length)
            # The orchestrator dials Ollama's native /api/chat (its think flag is why,
            # agent-loop.md 4.1); /v1/chat/completions is kept for any OpenAI-path client.
            if self.path.rstrip("/") == "/api/chat":
                self._stream_native_chat()
            else:
                self._stream_completion()
            return
        self._send_json(404, {"error": "not found"})

    def _stream_completion(self) -> None:
        """Stream a fixed OpenAI SSE completion the OllamaModelClient can parse."""
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        # Role chunk first, then the content, then the terminal stop chunk and the
        # [DONE] sentinel, exactly as api.md section 6 pins the framing.
        self.wfile.write(_completion_chunk({"role": "assistant"}, None).encode())
        self.wfile.write(_completion_chunk({"content": REPLY}, None).encode())
        self.wfile.write(_completion_chunk({}, "stop").encode())
        self.wfile.write(b"data: [DONE]\n\n")
        self.wfile.flush()

    def _stream_native_chat(self) -> None:
        """Stream a fixed native /api/chat NDJSON completion the OllamaModelClient parses.

        One content chunk, then the terminal ``done`` chunk carrying the native usage
        counts, matching the shape agent-loop.md 4.1 maps to ModelEvents.
        """
        self.send_response(200)
        self.send_header("Content-Type", "application/x-ndjson")
        self.end_headers()
        content = {"message": {"role": "assistant", "content": REPLY}, "done": False}
        done = {
            "message": {"role": "assistant", "content": ""},
            "done": True,
            "done_reason": "stop",
            "prompt_eval_count": 1,
            "eval_count": 1,
        }
        self.wfile.write((json.dumps(content) + "\n").encode())
        self.wfile.write((json.dumps(done) + "\n").encode())
        self.wfile.flush()


def main() -> None:
    """Serve the configured role until the container is stopped."""
    server = ThreadingHTTPServer(("0.0.0.0", PORT), Handler)
    print(f"stand-in role={ROLE} listening on :{PORT}", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
