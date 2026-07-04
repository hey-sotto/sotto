# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""whisper.cpp STT backend.

The whisper.cpp server is the multilingual STT fallback and the recognizer used in
the Linux + NVIDIA container deployment (server/stt/README.md). It exposes the
same OpenAI transcription shape as Parakeet, so this backend is a thin subclass of
the shared
:class:`~orchestrator.stt.backends.openai_compatible.OpenAiTranscriptionSttClient`
that only fixes the backend label. On the Mac it sits behind Parakeet as the
switchover target (:class:`~orchestrator.stt.fallback.FallbackSttClient`); in a
container it is the sole recognizer.

The orchestrator never loads whisper in-process: it forwards the complete
utterance over HTTP and normalizes the reply. CI exercises it only through a
mocked transport; a live run is a hardware-backed, self-hosted concern.
"""

from __future__ import annotations

import httpx

from orchestrator.stt.backends.openai_compatible import OpenAiTranscriptionSttClient


class WhisperCppSttClient(OpenAiTranscriptionSttClient):
    """An SttClient backed by an OpenAI-compatible whisper.cpp server."""

    def __init__(
        self,
        base_url: str,
        *,
        model: str,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        """Initialize the client.

        Arguments:
            base_url: Base URL of the whisper.cpp recognizer, from config not
                hardcoded. May carry a path prefix (for example a reverse-proxy
                mount); request URLs append the OpenAI path so the prefix survives.
            model: The default STT model tag sent when a request does not name
                one. Placeholder-safe; the server echoes the resolved name.
            http_client: Optional injected client, used by tests. When omitted a
                client is created and owned by this instance.
        """
        super().__init__(base_url, model=model, backend_name="whisper.cpp", http_client=http_client)
