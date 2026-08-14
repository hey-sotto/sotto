# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Sentence segmentation equivalent to StreamingSpeechSegmenter, and latency onsets (#379)."""

from __future__ import annotations

import re

_ABBREV = {"dr", "mr", "mrs", "ms", "st", "vs", "e.g", "i.e", "etc", "no", "fig"}
_TERMINATOR = re.compile(r"[.!?]")


def _is_real_terminator(text: str, i: int) -> bool:
    ch = text[i]
    if ch == ".":
        if 0 < i < len(text) - 1 and text[i - 1].isdigit() and text[i + 1].isdigit():
            return False
        if text[i : i + 3] == "..." or (i > 0 and text[i - 1] == "."):
            return False
        word = re.findall(r"[A-Za-z.]+$", text[:i])
        if word and word[0].rstrip(".").lower() in _ABBREV:
            return False
    return True


def first_closed_sentence_index(text: str) -> int | None:
    """Find the index of the first sentence-closing terminator in ``text``.

    Arguments:
        text: The text to scan.

    Returns:
        The index of the first real sentence terminator (`.`, `!`, or `?`),
        skipping decimals, ellipses, and known abbreviations, or None if no
        sentence closes within the text.
    """
    for m in _TERMINATOR.finditer(text):
        if _is_real_terminator(text, m.start()):
            return m.start()
    return None


class SentenceSegmenter:
    """Counts sentences in text using the same rules as first_closed_sentence_index."""

    def count(self, text: str) -> int:
        """Count the number of sentences in ``text``.

        Arguments:
            text: The text to segment.

        Returns:
            The number of sentences found. A trailing fragment with no
            terminator still counts as one sentence; empty (or whitespace-only)
            text counts as zero.
        """
        if not text.strip():
            return 0
        count, rest = 0, text
        idx = first_closed_sentence_index(rest)
        while idx is not None:
            count += 1
            rest = rest[idx + 1 :]
            idx = first_closed_sentence_index(rest)
        if rest.strip():
            count += 1
        return count
