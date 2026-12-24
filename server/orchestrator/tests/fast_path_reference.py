# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors

"""A reference reading of ``docs/specs/fast-path.json`` (fast-path design sections 1 and 4).

The phone matcher (#465 task 2) is Kotlin; this module is the same screen and grammar
written in Python straight from the data file, with no import from
``orchestrator.fast_replies``. The contract test runs the corpus through it, so a
positive that is wrong under the grammar, or a near miss that the grammar would accept,
fails here before any Kotlin exists. It is test support, not product code.
"""

from __future__ import annotations

import json
import re
import unicodedata
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from itertools import product
from pathlib import Path
from typing import Any

CONTRACT_PATH = Path(__file__).resolve().parents[3] / "docs" / "specs" / "fast-path.json"


def load_contract() -> dict[str, Any]:
    """Read the shared data file."""
    return json.loads(CONTRACT_PATH.read_text(encoding="utf-8"))


# ---------------------------------------------------------------------------
# The shared screen
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ScreenResult:
    """The outcome of the shared screen.

    Arguments:
        passes: True when the text survives every step.
        step: The declining step (``line_break``, ``punctuation``, ``empty``,
            ``length``, ``veto``), or None when it passes.
        word: The first vetoed word, for a ``veto`` decline.
        remainder: The words left after stripping, space joined, when it passes.
    """

    passes: bool
    step: str | None = None
    word: str | None = None
    remainder: str | None = None


class Screen:
    """The shared screen, built from the data file's ``screen`` section."""

    def __init__(self, contract: dict[str, Any]) -> None:
        screen = contract["screen"]
        norm = screen["normalization"]
        self.max_words: int = screen["max_words"]
        self.prefixes = [tuple(p.split()) for p in screen["polite_prefixes"]]
        self.suffixes = [tuple(s.split()) for s in screen["polite_suffixes"]]
        self.veto = {w for words in screen["veto"].values() for w in words}
        self.contraction_suffix: str = screen["veto_contraction_suffix"]
        self.lookalikes = {ord(c): "'" for c in norm["apostrophe_lookalikes"]}
        self.punctuation: str = norm["sentence_punctuation"]
        self.line_breaks: str = norm["line_breaks"]
        self.digit_joiners: str = norm["digit_joiners"]
        self.dotted = re.compile(norm["dotted_meridiem_pattern"])
        self._letter = re.compile(r"[^\W\d_]")

    def normalize(self, text: str) -> list[str]:
        """Screen step 1: lowercase words, apostrophes kept only between letters."""
        unified = unicodedata.normalize("NFKC", text.translate(self.lookalikes)).lower()
        out: list[str] = []
        for i, ch in enumerate(unified):
            if ch == "'":
                before = unified[i - 1] if i > 0 else ""
                after = unified[i + 1] if i + 1 < len(unified) else ""
                keep = bool(self._letter.fullmatch(before)) and bool(self._letter.fullmatch(after))
                out.append("'" if keep else " ")
            else:
                out.append(ch if ch.isalnum() else " ")
        return "".join(out).split()

    def _strip(self, words: list[str]) -> list[str]:
        for prefix in self.prefixes:
            if tuple(words[: len(prefix)]) == prefix:
                words = words[len(prefix) :]
                break
        for suffix in self.suffixes:
            if len(words) >= len(suffix) and tuple(words[-len(suffix) :]) == suffix:
                words = words[: -len(suffix)]
                break
        return words

    def _inner_decline(self, text: str) -> str | None:
        body = self.dotted.sub(r"\1m", unicodedata.normalize("NFKC", text).lower()).strip()
        if any(ch in self.line_breaks for ch in body):
            return "line_break"
        body = body.rstrip(self.punctuation)
        for i, ch in enumerate(body):
            if ch not in self.punctuation:
                continue
            joined = (
                ch in self.digit_joiners
                and 0 < i < len(body) - 1
                and body[i - 1].isdigit()
                and body[i + 1].isdigit()
            )
            if not joined:
                return "punctuation"
        return None

    def _and_joins_duration(self, words: list[str], i: int) -> bool:
        units = {"hour", "hours", "minute", "minutes"}
        before = words[i - 1] if i > 0 else ""
        after = words[i + 1] if i + 1 < len(words) else ""

        def counts(word: str) -> bool:
            return word in _NUMBER_WORDS or (word.isdigit() and 1 <= int(word) <= 99)

        if words[i + 1 : i + 3] == ["a", "half"]:
            tail = words[i + 3 :]
            if before in units:
                return not tail
            return counts(before) and len(tail) == 1 and tail[0] in units
        return before in units and counts(after)

    def run(self, text: str) -> ScreenResult:
        """Run the screen on a raw message."""
        declined = self._inner_decline(text)
        if declined:
            return ScreenResult(False, step=declined)
        words = self._strip(self.normalize(text))
        if not words:
            return ScreenResult(False, step="empty")
        if len(words) > self.max_words:
            return ScreenResult(False, step="length")
        for i, word in enumerate(words):
            if word.endswith(self.contraction_suffix):
                return ScreenResult(False, step="veto", word=word)
            if word in self.veto and not (word == "and" and self._and_joins_duration(words, i)):
                return ScreenResult(False, step="veto", word=word)
        return ScreenResult(True, remainder=" ".join(words))


# ---------------------------------------------------------------------------
# The grammar
# ---------------------------------------------------------------------------

_ONE_WORDS = (
    "one two three four five six seven eight nine ten eleven twelve thirteen "
    "fourteen fifteen sixteen seventeen eighteen nineteen"
)
_TEN_WORDS = "twenty thirty forty fifty sixty seventy eighty ninety"
_ONES = {w: i for i, w in enumerate(_ONE_WORDS.split(), start=1)}
_TENS = {w: 10 * i for i, w in enumerate(_TEN_WORDS.split(), start=2)}
_NUMBER_WORDS = set(_ONES) | set(_TENS)
_UNIT_SECONDS = {"second": 1, "minute": 60, "hour": 3600}


def _count(words: list[str]) -> int | None:
    """A number word one to ninety nine, or the digits 1 to 99. Never zero."""
    if len(words) == 1:
        word = words[0]
        if re.fullmatch(r"[1-9]\d?", word):
            return int(word)
        if word in _ONES:
            return _ONES[word]
        return _TENS.get(word)
    if len(words) == 2 and words[0] in _TENS and words[1] in _ONES and _ONES[words[1]] < 10:
        return _TENS[words[0]] + _ONES[words[1]]
    return None


def _unit(word: str) -> tuple[int, bool] | None:
    """Seconds per unit and whether the word is singular."""
    singular = word.removesuffix("s") if word.endswith("s") else word
    if singular not in _UNIT_SECONDS:
        return None
    return _UNIT_SECONDS[singular], word == singular


def _in_bounds(count: int, unit_seconds: int) -> bool:
    return 1 <= count <= (24 if unit_seconds == 3600 else 99)


def _counted(words: list[str], unit_word: str) -> int | None:
    """A count before a unit: ``a`` or ``an`` is one only before a singular unit."""
    unit = _unit(unit_word)
    if unit is None:
        return None
    if words in (["a"], ["an"]):
        return 1 if unit[1] else None
    return _count(words)


def _count_unit_seconds(count_words: list[str], unit_word: str) -> int | None:
    unit = _unit(unit_word)
    count = _counted(count_words, unit_word)
    if unit is None or count is None or not _in_bounds(count, unit[0]):
        return None
    return count * unit[0]


def _plain_count_seconds(count_words: list[str], unit_word: str) -> int | None:
    unit = _unit(unit_word)
    count = _count(count_words)
    if unit is None or count is None or not _in_bounds(count, unit[0]):
        return None
    return count * unit[0]


def _total(seconds: int | None) -> int | None:
    return seconds if seconds is not None and 1 <= seconds <= 86_400 else None


def parse_duration(words: list[str]) -> int | None:
    """The six ``{duration}`` forms of design section 1; None when no form fits."""
    n = len(words)
    if n >= 2:
        # {count} {unit}
        found = _count_unit_seconds(words[:-1], words[-1])
        if found is not None:
            return _total(found)
    # (a | an | one) (minute | hour) and a half
    if (
        n == 5
        and words[0] in ("a", "an", "one")
        and words[1] in ("minute", "hour")
        and words[2:] == ["and", "a", "half"]
    ):
        return _total(_UNIT_SECONDS[words[1]] * 3 // 2)
    # {count} and a half (minutes | hours)
    if n >= 5 and words[-4:-1] == ["and", "a", "half"] and words[-1] in ("minutes", "hours"):
        count = _count(words[:-4])
        unit = _unit(words[-1])
        if count is not None and unit is not None and _in_bounds(count, unit[0]):
            return _total(count * unit[0] + unit[0] // 2)
    # half (an hour | a minute)
    if words == ["half", "an", "hour"]:
        return 1800
    if words == ["half", "a", "minute"]:
        return 30
    # {count} (hour | hours) [and] {count} (minute | minutes), and minutes with seconds
    for big, small in (("hour", "minute"), ("minute", "second")):
        for k in range(1, n - 1):
            first = _unit(words[k])
            if first is None or first[0] != _UNIT_SECONDS[big]:
                continue
            rest = words[k + 1 :]
            if rest and rest[0] == "and":
                rest = rest[1:]
            if len(rest) < 2:
                continue
            second = _unit(rest[-1])
            if second is None or second[0] != _UNIT_SECONDS[small]:
                continue
            a = _count_unit_seconds(words[:k], words[k])
            b = _plain_count_seconds(rest[:-1], rest[-1])
            if a is not None and b is not None:
                return _total(a + b)
    return None


def _minutes_word(words: list[str]) -> int | None:
    """``{mm}``: ``oh`` plus one to nine, or ten to fifty nine."""
    if len(words) == 1 and re.fullmatch(r"(0[1-9]|[1-5]\d)", words[0]):
        return int(words[0])
    if len(words) == 2 and words[0] == "oh" and words[1] in _ONES and _ONES[words[1]] < 10:
        return _ONES[words[1]]
    count = _count(words)
    if count is not None and 10 <= count <= 59 and not (len(words) == 1 and words[0].isdigit()):
        return count
    return None


class Clock:
    """The ``{clock}`` and ``{meridiem}`` slots, from the data file's grammar."""

    def __init__(self, grammar: dict[str, Any]) -> None:
        self.meridiems = [(tuple(m["phrase"].split()), m) for m in grammar["meridiem"]["phrases"]]
        self.noon, self.midnight = grammar["clock"]["noon"], grammar["clock"]["midnight"]

    def _hours24(self, hour: int, meridiem: dict[str, Any]) -> int | None:
        """The 24-hour hour a phrase gives a 12-hour ``hour``, or None when out of its hours."""
        if hour in meridiem.get("midnight_hours", []):
            return 0
        if hour not in meridiem["hours"]:
            return None
        return hour % 12 + (12 if meridiem["period"] == "PM" else 0)

    def _bases(self, hour: int, meridiem: dict[str, Any] | None) -> list[int] | None:
        if meridiem is None:
            return [hour % 12 * 60, (hour % 12 + 12) * 60]
        h24 = self._hours24(hour, meridiem)
        return None if h24 is None else [h24 * 60]

    def parse(self, words: list[str]) -> tuple[int, ...] | None:
        """Candidate minutes of the day for a ``{clock}``, or None."""
        if words == ["noon"]:
            return (self.noon * 60,)
        if words == ["midnight"]:
            return (self.midnight * 60,)
        options: list[tuple[list[str], dict[str, Any] | None]] = [(words, None)]
        for phrase, meridiem in self.meridiems:
            if tuple(words[-len(phrase) :]) == phrase and len(words) > len(phrase):
                options.append((words[: -len(phrase)], meridiem))
        found: set[int] = set()
        for body, meridiem in options:
            found |= self._body(body, meridiem)
        return tuple(sorted(found)) or None

    def _hour(self, word: str) -> int | None:
        value = _count([word])
        return value if value is not None and 1 <= value <= 12 else None

    def _body(self, body: list[str], meridiem: dict[str, Any] | None) -> set[int]:
        out: set[int] = set()

        def add(hour: int, offset: int, minutes: int = 0) -> None:
            bases = self._bases(hour, meridiem)
            for base in bases or []:
                out.add((base + minutes + offset) % 1440)

        if not body:
            return out
        hour = self._hour(body[0])
        # {h} [o'clock]
        if hour is not None and body[1:] in ([], ["o'clock"]):
            add(hour, 0)
        # {h} {mm}
        if hour is not None and len(body) > 1:
            mm = _minutes_word(body[1:])
            if mm is not None:
                add(hour, 0, mm)
        # (half | quarter) past {h}, quarter to {h}
        if len(body) == 3 and body[1] in ("past", "to"):
            h = self._hour(body[2])
            if h is not None:
                if body[0] == "half" and body[1] == "past":
                    add(h, 30)
                elif body[0] == "quarter" and body[1] == "past":
                    add(h, 15)
                elif body[0] == "quarter" and body[1] == "to":
                    add(h, -15)
        # 24-hour {H} [{mm}], no meridiem
        if meridiem is None:
            for k in (1, 2):
                big = _count(body[:k])
                if big is None or not 13 <= big <= 23:
                    continue
                if len(body) == k:
                    out.add(big * 60)
                else:
                    mm = _minutes_word(body[k:])
                    if mm is not None:
                        out.add(big * 60 + mm)
        return out

    @staticmethod
    def resolve(candidates: tuple[int, ...], now: str) -> int:
        """Pick the candidate that comes next after ``now`` (strictly later)."""
        hh, mm = now.split(":")
        current = int(hh) * 60 + int(mm)
        return min(candidates, key=lambda c: ((c - current) % 1440) or 1440)


# --- the template language -------------------------------------------------

_Node = tuple[str, Any]


def _tokens(template: str) -> list[str]:
    return re.findall(r"\{[a-z_]+\}|[()\[\]|]|[^\s()\[\]|{}]+", template)


def _parse_alts(tokens: list[str], i: int, close: str) -> tuple[list[list[_Node]], int]:
    alts: list[list[_Node]] = [[]]
    while i < len(tokens) and tokens[i] != close:
        tok = tokens[i]
        if tok == "|":
            alts.append([])
            i += 1
        elif tok in ("(", "["):
            inner, i = _parse_alts(tokens, i + 1, ")" if tok == "(" else "]")
            alts[-1].append(("alt" if tok == "(" else "opt", inner))
        elif tok.startswith("{"):
            alts[-1].append(("slot", tok[1:-1]))
            i += 1
        else:
            alts[-1].append(("lit", tok))
            i += 1
    return alts, i + 1


def parse_template(template: str) -> list[_Node]:
    """Parse ``(a | b)``, ``[x]`` and ``{slot}`` into a node list."""
    alts, _ = _parse_alts([*_tokens(template), ")"], 0, ")")
    assert len(alts) == 1, template
    return alts[0]


def template_words(template: str) -> set[str]:
    """The literal words of a template, for the veto-overlap check."""
    return {t for t in _tokens(template) if not re.fullmatch(r"\{[a-z_]+\}|[()\[\]|]", t)}


@dataclass(frozen=True)
class Match:
    """A grammar match.

    Arguments:
        intent: The intent name.
        tool: The phone tool, or None for the time.
        arguments: The tool arguments.
    """

    intent: str
    tool: str | None
    arguments: tuple[tuple[str, Any], ...]

    @property
    def args(self) -> dict[str, Any]:
        """The arguments as a dict."""
        return dict(self.arguments)


class Grammar:
    """The phone matcher: screen, contact check, then the whole-sentence grammar."""

    def __init__(self, contract: dict[str, Any]) -> None:
        self.screen = Screen(contract)
        contact = contract["screen"]["contact"]
        self.max_name_words: int = contact["max_name_words"]
        self.ignore_words = frozenset(contact["ignore_words"])
        grammar = contract["grammar"]
        self.clock = Clock(grammar)
        self.lights = [tuple(w.split()) for w in grammar["light_words"]]
        self.intents = [
            (i["intent"], i["tool"], i["argument"], [parse_template(t) for t in i["templates"]])
            for i in grammar["intents"]
        ]

    def _slot(self, name: str) -> Callable[[list[str]], Any]:
        def light(words: list[str]) -> bool | None:
            return True if tuple(words) in self.lights else None

        def unit(words: list[str]) -> Any:
            return _unit(words[0]) if len(words) == 1 else None

        return {
            "count": lambda w: ("count", tuple(w)) if (_count(w) or w in (["a"], ["an"])) else None,
            "unit": unit,
            "duration": lambda w: parse_duration(w),
            "clock": self.clock.parse,
            "light": light,
        }[name]

    def _walk(
        self, nodes: list[_Node], words: list[str], i: int, env: dict[str, Any]
    ) -> Iterator[tuple[int, dict[str, Any]]]:
        if not nodes:
            yield i, env
            return
        head, rest = nodes[0], nodes[1:]
        kind, payload = head
        steps: list[tuple[int, dict[str, Any]]] = []
        if kind == "lit":
            if i < len(words) and words[i] == payload:
                steps.append((i + 1, env))
        elif kind in ("alt", "opt"):
            if kind == "opt":
                steps.append((i, env))
            for alt in payload:
                steps.extend(self._walk(alt, words, i, env))
        else:
            parse = self._slot(payload)
            for j in range(i + 1, len(words) + 1):
                value = parse(words[i:j])
                if value is not None:
                    steps.append((j, {**env, payload: (value, tuple(words[i:j]))}))
        for j, env2 in steps:
            yield from self._walk(rest, words, j, env2)

    def _build(
        self, intent: str, tool: str | None, argument: str | None, env: dict[str, Any], now: str
    ) -> Match | None:
        args: dict[str, Any] = {}
        if argument == "duration_seconds":
            if "duration" in env:
                args[argument] = env["duration"][0]
            else:
                count_words = list(env["count"][1])
                unit_word = env["unit"][1][0]
                seconds = _count_unit_seconds(count_words, unit_word)
                if _total(seconds) is None:
                    return None
                args[argument] = seconds
        elif argument == "time":
            minutes = self.clock.resolve(env["clock"][0], now)
            args[argument] = f"{minutes // 60:02d}:{minutes % 60:02d}"
        elif argument == "on":
            args[argument] = env["on"]
        elif argument == "action":
            args[argument] = intent
        return Match(intent, tool, tuple(sorted(args.items())))

    def contact_words(self, names: list[str] | None) -> set[str]:
        """The words the contact check compares against (``screen.contact`` in the contract).

        Each name is normalized on its own. A name of more than ``max_name_words`` words
        contributes nothing; a shorter one contributes its words minus ``ignore_words``.

        Arguments:
            names: Display names and nicknames from the phone's contact book.
        """
        words: set[str] = set()
        for name in names or []:
            parts = self.screen.normalize(name)
            if len(parts) <= self.max_name_words:
                words |= set(parts) - self.ignore_words
        return words

    def match(
        self, text: str, contacts: list[str] | None = None, now: str = "09:00"
    ) -> Match | None:
        """Run the screen, the contact check and the grammar; None means decline."""
        screened = self.screen.run(text)
        if not screened.passes:
            return None
        words = (screened.remainder or "").split()
        contact_words = self.contact_words(contacts)
        if contact_words & set(words):
            return None
        found: set[Match] = set()
        for intent, tool, argument, templates in self.intents:
            for template in templates:
                for end, env in self._walk(template, words, 0, {}):
                    if end != len(words):
                        continue
                    if argument == "on":
                        env = {**env, "on": self._on_value(template, words)}
                    built = self._build(intent, tool, argument, env, now)
                    if built is not None:
                        found.add(built)
        return found.pop() if len(found) == 1 else None

    @staticmethod
    def _on_value(template: list[_Node], words: list[str]) -> bool:
        return "on" in words and "off" not in words


def all_expansions(templates: list[str]) -> list[list[str]]:
    """Every literal word sequence a template can produce, slots left as ``{name}``."""

    def expand(nodes: list[_Node]) -> list[list[str]]:
        results: list[list[str]] = [[]]
        for kind, payload in nodes:
            if kind == "lit":
                options = [[payload]]
            elif kind == "slot":
                options = [["{" + payload + "}"]]
            else:
                options = [seq for alt in payload for seq in expand(alt)]
                if kind == "opt":
                    options.append([])
            results = [r + o for r, o in product(results, options)]
        return results

    return [seq for t in templates for seq in expand(parse_template(t))]
