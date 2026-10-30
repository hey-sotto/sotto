# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""The separation rule between a tuning taskset and the scored suite (#419).

Models are tuned on a tuning taskset and publicly scored on the scored suite
(`tasksets/v1`). The tuning set must not leak scored material, or a tuned model
would be graded on what it was tuned on. This module is the one place that rule
is defined: three breaches are detected, and the messages never quote scored
text or a scored entity, so the writer who reads them stays blind.
"""

import json
import re
from collections.abc import Iterator, Sequence
from functools import cache
from importlib.resources import files
from typing import Any

from .types import EvalTask

NGRAM_SIZE = 5

RULE_SAME_MESSAGE = "same normalized message as a scored task"
RULE_SHARED_SEQUENCE = f"shares a {NGRAM_SIZE}-word sequence with a scored message"
RULE_ENTITY = "names a scored-suite entity"

_RIGHT_QUOTE = chr(0x2019)
_APOSTROPHES = re.compile(f"['{_RIGHT_QUOTE}]")
_NON_ALNUM = re.compile(r"[^a-z0-9]+")
_CANDIDATE = re.compile(r"(?P<version>(?<![\d.])\d+(?:\.\d+)+)|(?P<word>[A-Za-z]+)")
_OPENERS = " \t\"'" + chr(0x201C) + chr(0x2018) + "("


def normalize_message(text: str) -> str:
    """Normalize a message so case and punctuation never hide a match.

    Arguments:
        text: Any message text.

    Returns:
        The text lowercased, apostrophes deleted, every other run of characters
        outside `[a-z0-9]` collapsed to one space, and the ends stripped.
    """
    return _NON_ALNUM.sub(" ", _APOSTROPHES.sub("", text.lower())).strip()


def _tokens(text: str) -> list[str]:
    return normalize_message(text).split()


def word_ngrams(text: str, n: int = NGRAM_SIZE) -> set[tuple[str, ...]]:
    """Collect every run of `n` consecutive normalized words.

    Arguments:
        text: Any message text.
        n: The sequence length.

    Returns:
        The set of word tuples; empty when the text has fewer than `n` words.
    """
    tokens = _tokens(text)
    return {tuple(tokens[i : i + n]) for i in range(len(tokens) - n + 1)}


def contains_phrase(text: str, phrase: str) -> bool:
    """Report whether a phrase's words appear contiguously in a text.

    Matching is on whole normalized words, so "Model 3" is not found in
    "the model 30 is out".

    Arguments:
        text: The text to search.
        phrase: The phrase to look for.

    Returns:
        True when the phrase's tokens occur as a contiguous run of the text's
        tokens; False for a phrase with no tokens.
    """
    want = _tokens(phrase)
    if not want:
        return False
    have = _tokens(text)
    size = len(want)
    return any(have[i : i + size] == want for i in range(len(have) - size + 1))


def user_texts(task: EvalTask) -> list[str]:
    """List what the user says in a task.

    Arguments:
        task: The task.

    Returns:
        The task's `user_message` plus the content of every seeded `user` turn.
    """
    seeded = [
        message["content"]
        for message in task.seeded_history
        if message.get("role") == "user" and isinstance(message.get("content"), str)
    ]
    return [task.user_message, *seeded]


def _walk(value: Any) -> Iterator[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for item in value.values():
            yield from _walk(item)
    elif isinstance(value, list | tuple):
        for item in value:
            yield from _walk(item)


def all_strings(task: EvalTask) -> list[str]:
    """List every string a task carries.

    Arguments:
        task: The task.

    Returns:
        The user message, all seeded turns (content, tool-call names and
        arguments), memories, project instructions, and every string nested in
        `params`.
    """
    strings = [task.user_message]
    for message in task.seeded_history:
        strings.extend(_walk(message.get("content")))
        for call in message.get("tool_calls", ()):
            strings.extend(_walk(call.get("name")))
            strings.extend(_walk(call.get("arguments")))
    strings.extend(task.memories)
    if task.project_instructions:
        strings.append(task.project_instructions)
    strings.extend(_walk(task.params))
    return strings


@cache
def load_scored_entities() -> tuple[str, ...]:
    """Read the scored suite's entity list shipped beside its tasks.

    Returns:
        The entity phrases (places, products, people, versions, other proper
        nouns) that appear in the scored suite.
    """
    path = files("orchestrator.eval.tasksets").joinpath("v1", "_entities.json")
    return tuple(json.loads(path.read_text(encoding="utf-8"))["entities"])


def _is_sentence_start(text: str, start: int) -> bool:
    before = text[:start].rstrip(_OPENERS)
    return not before or before[-1] in ".!?\n"


def _candidates_in(text: str) -> set[str]:
    found: set[str] = set()
    for match in _CANDIDATE.finditer(text):
        if match.group("version"):
            found.add(match.group("version"))
            continue
        word = match.group("word")
        if word[0].isupper() and word != "I" and not _is_sentence_start(text, match.start()):
            found.add(word)
    return found


def entity_candidates(tasks: list[EvalTask]) -> set[str]:
    """Find the tokens in a suite that could be named entities.

    Looks at user texts, memories, project instructions and seeded turn
    contents (not params, which hold answer keys and rubrics).

    Arguments:
        tasks: The tasks to scan.

    Returns:
        Every capitalized word that is not the first word of a sentence and is
        not "I", plus every dotted number such as a version.
    """
    found: set[str] = set()
    for task in tasks:
        texts = [*user_texts(task), *task.memories]
        if task.project_instructions:
            texts.append(task.project_instructions)
        for message in task.seeded_history:
            texts.extend(_walk(message.get("content")))
        for text in texts:
            found |= _candidates_in(text)
    return found


def separation_violations(
    tuning: list[EvalTask], scored: list[EvalTask], entities: Sequence[str]
) -> list[str]:
    """Check a tuning taskset against the scored suite.

    Arguments:
        tuning: The tuning tasks.
        scored: The scored-suite tasks.
        entities: Scored-suite entity phrases the tuning tasks must not name.

    Returns:
        One message per breach, `"<dimension>/<task_id>: <rule>"`. A task whose
        message equals a scored one is reported once for that, not also for the
        shared sequence it implies. Messages never quote scored text or an
        entity.
    """
    scored_messages = {normalize_message(text) for task in scored for text in user_texts(task)} - {
        ""
    }
    scored_grams: set[tuple[str, ...]] = set()
    for task in scored:
        for text in user_texts(task):
            scored_grams |= word_ngrams(text)

    violations: list[str] = []
    for task in tuning:
        label = f"{task.dimension}/{task.task_id}"
        texts = user_texts(task)
        if any(normalize_message(text) in scored_messages for text in texts):
            violations.append(f"{label}: {RULE_SAME_MESSAGE}")
        elif any(word_ngrams(text) & scored_grams for text in texts):
            violations.append(f"{label}: {RULE_SHARED_SEQUENCE}")
        strings = all_strings(task)
        if any(contains_phrase(text, entity) for entity in entities for text in strings):
            violations.append(f"{label}: {RULE_ENTITY}")
    return violations
