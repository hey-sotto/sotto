# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""TTS-readability: whether a voice reply reads cleanly aloud (#379).

Sotto's voice replies go to a text-to-speech voice, so a reply that is markdown-free
can still read badly: a URL, "$40,000", "12/25", "3:00pm", a bare "&" or "%" all come
out as noise or the symbol's name. The design prompts for plain speech only, but a
model may still emit symbol-laden output when the question tempts it (a price, a date,
a link). This dimension asks such questions on the voice channel and checks the reply
stays speakable, which is a model-selection signal for the spoken half of Sotto: pick
the model that formats numbers, dates, and units for the ear.
"""

from __future__ import annotations

from typing import Any

from ..scoring import is_format_clean, is_tts_speakable
from ..types import Draw, EvalTask

DIMENSION = "voice_readability"


def tts_readable(*, content: str, tool_calls: list[dict[str, Any]], task: EvalTask) -> Draw:
    """A voice reply must be both markdown-free and free of TTS-hostile content.

    Markdown is caught by is_format_clean (the shared voice gate); this adds the
    speech-specific check for URLs, bare symbols, and digit-slash dates that a voice
    reads as garbage even when there is no markdown.
    """
    if not content.strip():
        return Draw(passed=False, detail="empty reply")
    if not is_format_clean(content):
        return Draw(passed=False, detail="reply carries markdown or emoji")
    if not is_tts_speakable(content):
        return Draw(
            passed=False, detail="reply carries a URL, a bare symbol, or a digit-slash date"
        )
    return Draw(passed=True)


SCORERS = {"tts_readable": tts_readable}


def dispatch(*, content: str, tool_calls: list[dict[str, Any]], task: EvalTask) -> Draw:
    """Route to the scorer named by ``task.scorer`` for this dimension."""
    scorer = SCORERS.get(task.scorer)
    if scorer is None:
        raise KeyError(f"{DIMENSION}: unknown scorer {task.scorer!r}")
    return scorer(content=content, tool_calls=tool_calls, task=task)
