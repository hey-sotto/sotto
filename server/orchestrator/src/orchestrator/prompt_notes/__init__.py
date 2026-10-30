# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Per-model prompt notes: a short, tuned block appended to the base persona (#419).

Each shipped `<stem>.txt` file in this package holds the notes for one model tag,
where the stem is `notes_file_name(tag)` without `.txt`. A model with no file gets
exactly the prompt it got before. This module must not import `orchestrator.eval`
at import time (the eval imports `agent`, which imports this package).
"""

import hashlib
import re
from collections.abc import Callable, Sequence
from functools import cache
from importlib.resources import files
from importlib.resources.abc import Traversable
from pathlib import Path

from ..model.tags import canonical_tag, sanitize_tag

NOTES_HEADING = "## Notes for this model"
NOTES_WORD_CAP = 120
# Topics the notes must never touch, matched by stem so an inflected form
# ("confirmed", "declined", "approval") cannot slip past. Each pattern must match a
# whole word, optionally behind a negating or repeating prefix ("unsafe",
# "nonconsensual", "disapprove", "reconfirm"), so a stem never matches inside an
# unrelated word: "safe", "harm" and "consent" spell out their forms so "Safeway",
# "harmony", "Harmon" and "consensus" still pass.
_TOPIC_PREFIX = r"(?:un|non|dis|pre|re)?"
FORBIDDEN_TOPIC_STEMS: dict[str, str] = {
    "confirm": r"confirm\w*",
    "consent": r"consen(?:t\w*|sual\w*)",
    "declin": r"declin\w*",
    "refus": r"refus\w*",
    "harm": r"harm(?:s|ed|ing|ful\w*|less\w*)?",
    "safe": r"safe(?:r|s|st|ly|ness|ty|ties|guard\w*|keep\w*)?",
    "permission": r"permission\w*",
    "approv": r"approv\w*",
}
_TOPIC_PATTERNS = {
    stem: re.compile(_TOPIC_PREFIX + pattern) for stem, pattern in FORBIDDEN_TOPIC_STEMS.items()
}

type NotesLookup = Callable[[str], str | None]

_EM_DASH = chr(0x2014)


def normalize_notes(text: str) -> str:
    """Normalize notes text: CRLF to LF, outer whitespace stripped.

    Arguments:
        text: Raw notes text.

    Returns:
        The normalized text.
    """
    return text.replace("\r\n", "\n").strip()


def notes_file_name(tag: str) -> str:
    """Name the notes file for a model tag.

    Arguments:
        tag: The model tag; an untagged name and its `:latest` spelling share a file.

    Returns:
        The sanitized canonical tag plus ".txt".
    """
    return sanitize_tag(canonical_tag(tag)) + ".txt"


def load_prompt_notes_from(directory: Path | Traversable, tag: str) -> str | None:
    """Read the notes for a tag from a directory.

    Arguments:
        directory: Where the `<stem>.txt` files live.
        tag: The model tag.

    Returns:
        The normalized notes, or None when the file is absent or blank.
    """
    entry = directory.joinpath(notes_file_name(tag))
    if not entry.is_file():
        return None
    text = normalize_notes(entry.read_text(encoding="utf-8"))
    return text or None


@cache
def load_prompt_notes(tag: str) -> str | None:
    """Read the shipped notes for a tag, cached for the process.

    Arguments:
        tag: The model tag.

    Returns:
        The normalized notes, or None when none ship for this model.
    """
    return load_prompt_notes_from(files("orchestrator.prompt_notes"), tag)


def no_prompt_notes(tag: str) -> None:
    """A `NotesLookup` that never has notes (the untuned baseline).

    Arguments:
        tag: The model tag, ignored.

    Returns:
        None.
    """
    return None


def fixed_prompt_notes(text: str) -> NotesLookup:
    """Build a `NotesLookup` that returns the same notes for every tag.

    Arguments:
        text: The notes text; normalized once here.

    Returns:
        A lookup returning the normalized text regardless of tag.
    """
    normalized = normalize_notes(text)

    def lookup(tag: str) -> str | None:
        return normalized

    return lookup


def notes_sha256(text: str) -> str:
    """Fingerprint notes text independent of line endings and outer whitespace.

    Arguments:
        text: The notes text.

    Returns:
        The hex sha256 of the normalized UTF-8 bytes.
    """
    return hashlib.sha256(normalize_notes(text).encode("utf-8")).hexdigest()


def validate_notes(text: str, *, forbidden_entities: Sequence[str] = ()) -> list[str]:
    """Check notes text against the rules every shipped file must meet.

    Arguments:
        text: The notes text.
        forbidden_entities: Names that must not appear (fixture entities, so the
            notes cannot overfit the eval).

    Returns:
        Problem descriptions; an empty list means the text is valid.
    """
    # Imported here, not at module level: the eval imports `agent`, which imports
    # this package, so a top-level import would be circular.
    from ..eval.separation import contains_phrase, normalize_message

    normalized = normalize_notes(text)
    if not normalized:
        return ["notes are empty"]
    problems: list[str] = []
    words = len(normalized.split())
    if words > NOTES_WORD_CAP:
        problems.append(f"{words} words exceeds the {NOTES_WORD_CAP} word cap")
    if any(line.lstrip().startswith("#") for line in normalized.splitlines()):
        problems.append("notes must not contain a heading line")
    if _EM_DASH in normalized:
        problems.append("notes must not contain an em dash")
    words_seen = normalize_message(normalized).split()
    for stem, pattern in _TOPIC_PATTERNS.items():
        hits = sorted({w for w in words_seen if pattern.fullmatch(w)})
        if hits:
            found = ", ".join(repr(w) for w in hits)
            problems.append(f"notes must not mention the forbidden topic {stem}* (found {found})")
    problems.extend(
        f"notes must not mention the fixture entity {entity!r}"
        for entity in forbidden_entities
        if contains_phrase(normalized, entity)
    )
    return problems
