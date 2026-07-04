# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Speech-to-text client boundary for the orchestrator.

The ``/v1/audio/transcriptions`` endpoint (audio.md section 5) talks to a
recognizer only through the :class:`~orchestrator.stt.types.SttClient` protocol,
so the batch Parakeet server, the whisper.cpp fallback, and the scripted test
fake are interchangeable behind one interface.
"""

from __future__ import annotations
