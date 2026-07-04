# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Text-to-speech client boundary for the orchestrator.

The ``/v1/audio/speech`` endpoint (audio.md section 6) talks to a synthesizer
only through the :class:`~orchestrator.tts.types.TtsClient` protocol, so the
Kokoro-FastAPI server and the scripted test fake are interchangeable behind one
interface. Synthesis streams: the endpoint proxies the backend's chunked audio
sentence by sentence so playback starts on the first chunk.
"""

from __future__ import annotations
