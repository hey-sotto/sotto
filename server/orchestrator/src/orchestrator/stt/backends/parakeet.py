# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors

"""Parakeet STT backend.

Talks to the Mac recognizer service (Parakeet TDT 0.6B v2 int8 through sherpa-onnx,
on the CPU, loopback port 8001; server/stt/CLAUDE.md) and normalizes its
``verbose_json`` response into a Transcript.

The service is a separate process supervised by the mac-app, so this backend never
loads a model in-process: it forwards the utterance to the recognizer over HTTP, as
a stream when the body arrives raw, and shapes the reply (docs/specs/audio.md
sections 5 and 12). The wire behavior lives in the shared
:class:`~orchestrator.stt.backends.openai_compatible.OpenAiTranscriptionSttClient`;
this subclass only fixes the backend label. CI exercises it only through a mocked
transport; a live run against a real recognizer is a hardware-backed, self-hosted
concern.
"""

from __future__ import annotations

import httpx

from orchestrator.stt.backends.openai_compatible import OpenAiTranscriptionSttClient


class ParakeetSttClient(OpenAiTranscriptionSttClient):
    """An SttClient backed by an OpenAI-compatible Parakeet server."""

    def __init__(
        self,
        base_url: str,
        *,
        model: str,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        """Initialize the client.

        Arguments:
            base_url: Base URL of the Parakeet recognizer, from config not
                hardcoded. May carry a path prefix (for example a reverse-proxy
                mount); request URLs append the OpenAI path so the prefix survives.
            model: The default STT model tag sent when a request does not name
                one. Placeholder-safe; the server echoes the resolved name.
            http_client: Optional injected client, used by tests. When omitted a
                client is created and owned by this instance.
        """
        super().__init__(base_url, model=model, backend_name="parakeet", http_client=http_client)
