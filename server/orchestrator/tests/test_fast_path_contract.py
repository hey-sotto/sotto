# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors

"""Locks ``fast_replies.py`` to the shared fast-path data file (design sections 1 and 4).

``docs/specs/fast-path.json`` holds the screen, the phone grammar, the reply vocabulary
and the corpus. The phone matcher (Kotlin, #465 task 2) and the Mac's template replies
(#467) both read it; this module is the Mac half of the lock, following
``test_audio_contract.py``. ``tests/fast_path_reference.py`` reads the same file with no
import from ``fast_replies``, so the corpus is also proven against the grammar here: a
positive the grammar would not match, or a near miss it would, fails the build.
"""

from __future__ import annotations

import json
import re
from collections import Counter
from typing import Any

import pytest

from fast_path_reference import (
    CONTRACT_PATH,
    Grammar,
    Screen,
    all_expansions,
    load_contract,
    template_words,
)
from orchestrator import fast_replies as fr
from orchestrator.model.types import ToolCall, ToolResult

CONTRACT = load_contract()
SCREEN = Screen(CONTRACT)
GRAMMAR = Grammar(CONTRACT)

# The design's Evaluation categories, then the Mac-screen rulings and near-template forms.
DESIGN_CATEGORIES = {
    "negations",
    "questions",
    "extra_clauses",
    "self_corrections",
    "hedges",
    "other_places_and_times",
    "contact_names",
    "chatter",
    "out_of_range",
}
RULING_CATEGORIES = {
    "sentence_punctuation",
    "line_breaks",
    "unicode_lookalikes",
    "unsupported_forms",
}


def _ids(entries: list[dict[str, Any]]) -> list[str]:
    return [repr(e["text"])[:60] for e in entries]


# ---------------------------------------------------------------------------
# The file itself
# ---------------------------------------------------------------------------


def test_contract_is_versioned_and_documents_the_heldout_slot() -> None:
    assert CONTRACT["version"] == "1"
    heldout = CONTRACT["heldout"]
    assert heldout["minimum"] >= 100
    assert "must not read the grammar" in heldout["rule"]
    # The held-out set is written separately and never lives in this file.
    assert not [key for key in CONTRACT if key.startswith("heldout_")]


def test_corpus_sizes_and_categories() -> None:
    assert len(CONTRACT["positives"]) >= 150
    assert len(CONTRACT["near_misses"]) >= 300
    counts = Counter(entry["category"] for entry in CONTRACT["near_misses"])
    assert set(counts) == DESIGN_CATEGORIES | RULING_CATEGORIES
    # Spread: every design category carries real weight, not a token entry.
    assert all(counts[category] >= 10 for category in DESIGN_CATEGORIES | RULING_CATEGORIES)
    intents = {entry["intent"] for entry in CONTRACT["positives"]}
    assert intents == {i["intent"] for i in CONTRACT["grammar"]["intents"]}


def test_corpus_is_sorted_and_one_object_per_line() -> None:
    lines = CONTRACT_PATH.read_text(encoding="utf-8").splitlines()
    for name in ("positives", "near_misses", "screen_vectors"):
        start = lines.index(f'  "{name}": [')
        body = []
        for line in lines[start + 1 :]:
            if line.startswith("  ]"):
                break
            assert line.startswith("    {") and line.rstrip(",").endswith("}"), line
            body.append(json.loads(line.rstrip(",")))
        assert body == CONTRACT[name]
    positives = [(e["intent"], e["text"], e.get("now", "")) for e in CONTRACT["positives"]]
    assert positives == sorted(positives)
    categories = list(
        dict.fromkeys(entry["category"] for entry in CONTRACT["near_misses"]),
    )
    assert len(categories) == len(set(categories)), "near misses must be grouped by category"
    for category in categories:
        texts = [
            (e["text"], tuple(e.get("contacts", [])))
            for e in CONTRACT["near_misses"]
            if e["category"] == category
        ]
        assert texts == sorted(texts)
    vectors = [(e["text"], tuple(e.get("contacts", []))) for e in CONTRACT["screen_vectors"]]
    assert vectors == sorted(vectors)


def test_corpus_has_no_duplicate_entries() -> None:
    def key(entry: dict[str, Any]) -> tuple[Any, ...]:
        return (entry["text"], tuple(entry.get("contacts", [])), entry.get("now"))

    for name in ("positives", "near_misses", "screen_vectors"):
        keys = [key(entry) for entry in CONTRACT[name]]
        assert len(keys) == len(set(keys)), name
    positives = {key(e)[:2] for e in CONTRACT["positives"]}
    near = {key(e)[:2] for e in CONTRACT["near_misses"]}
    assert not positives & near, "a request cannot both match and decline"


# ---------------------------------------------------------------------------
# fast_replies.py against the screen section
# ---------------------------------------------------------------------------


def test_screen_parameters_match_fast_replies() -> None:
    screen = CONTRACT["screen"]
    assert screen["max_words"] == fr.MAX_WORDS
    assert [tuple(p.split()) for p in screen["polite_prefixes"]] == list(fr.POLITE_PREFIXES)
    assert [tuple(s.split()) for s in screen["polite_suffixes"]] == list(fr.POLITE_SUFFIXES)


def test_veto_list_matches_fast_replies_by_group() -> None:
    groups = CONTRACT["screen"]["veto"]
    assert set(groups) == {
        "negation",
        "hedge",
        "clause",
        "question",
        "other_people_and_tools",
        "reference",
        "other_times_and_amounts",
    }
    words = [word for group in groups.values() for word in group]
    assert len(words) == len(set(words)), "a word sits in one group"
    assert set(words) == fr.VETO_WORDS
    for group, expected in (
        ("negation", fr._NEGATIONS),
        ("hedge", fr._HEDGES),
        ("clause", fr._CLAUSES),
        ("question", fr._QUESTIONS),
        ("other_people_and_tools", fr._OTHERS),
        ("reference", fr._REFERENCES),
        ("other_times_and_amounts", fr._TIMES),
    ):
        assert groups[group] == expected.split()
    assert CONTRACT["screen"]["veto_contraction_suffix"] == "n't"
    assert "cannot" in groups["negation"]


def test_normalization_character_sets_match_fast_replies() -> None:
    norm = CONTRACT["screen"]["normalization"]
    assert set(norm["apostrophe_lookalikes"]) == {chr(code) for code in fr._APOSTROPHE_LOOKALIKES}
    assert norm["sentence_punctuation"] == fr._SENTENCE_PUNCTUATION
    assert norm["dotted_meridiem_pattern"] == fr._DOTTED_MERIDIEM.pattern
    assert norm["unicode_form"] == "NFKC"
    assert set(norm["digit_joiners"]) == {".", ":"}


def test_line_break_set_is_what_splitlines_splits_on() -> None:
    listed = set(CONTRACT["screen"]["normalization"]["line_breaks"])
    splits = {chr(c) for c in range(0x110000) if len(f"a{chr(c)}b".splitlines()) == 2}
    assert listed == splits


def test_and_exception_examples_follow_the_rule() -> None:
    exception = CONTRACT["screen"]["and_exception"]
    for text in exception["passes"]:
        assert fr.screen_request(text), text
        assert SCREEN.run(text).passes, text
    for text in exception["declines"]:
        assert not fr.screen_request(text), text
        assert SCREEN.run(text).step == "veto", text


# ---------------------------------------------------------------------------
# Screen vectors
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("vector", CONTRACT["screen_vectors"], ids=_ids(CONTRACT["screen_vectors"]))
def test_screen_vector_under_the_reference_and_the_mac(vector: dict[str, Any]) -> None:
    text = vector["text"]
    result = SCREEN.run(text)
    if vector.get("step") == "contact":
        # The contact step is phone only: the shared screen passes, then a contact word declines.
        assert result.passes
        contact_words = GRAMMAR.contact_words(vector["contacts"])
        assert vector["word"] in contact_words
        assert vector["word"] in (result.remainder or "").split()
        assert GRAMMAR.match(text, vector["contacts"]) is None
        assert vector["mac_passes"] is True
        assert vector["mac_reason"]
        assert fr.screen_request(text) is True
        return
    assert result.passes is vector["passes"]
    if vector["passes"]:
        assert result.remainder == vector["remainder"]
    else:
        assert result.step == vector["step"]
        assert result.word == vector.get("word")
    # The Mac screen is the same screen. It may decline more than the phone's design screen,
    # never less: a vector where it differs carries mac_passes and a reason.
    mac_expected = vector.get("mac_passes", vector["passes"])
    assert fr.screen_request(text) is mac_expected
    if "mac_passes" in vector:
        assert vector["mac_reason"]


def test_mac_screen_never_passes_what_the_phone_screen_declines_without_a_reason() -> None:
    for vector in CONTRACT["screen_vectors"]:
        if not vector["passes"] and vector.get("step") != "contact":
            assert "mac_passes" not in vector, vector["text"]


# ---------------------------------------------------------------------------
# The corpus against the grammar and the Mac screen
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("entry", CONTRACT["positives"], ids=_ids(CONTRACT["positives"]))
def test_positive_matches_its_intent_and_arguments(entry: dict[str, Any]) -> None:
    matched = GRAMMAR.match(entry["text"], entry.get("contacts"), entry.get("now", "09:00"))
    assert matched is not None, entry["text"]
    assert matched.intent == entry["intent"]
    assert matched.tool == entry["tool"]
    assert matched.args == entry["arguments"]
    # A phone-handled request is the same plain request the Mac would template, so the
    # shared screen must pass it on both sides.
    assert fr.screen_request(entry["text"]), entry["text"]


@pytest.mark.parametrize("entry", CONTRACT["positives"], ids=_ids(CONTRACT["positives"]))
def test_positive_reply_is_what_the_mac_would_say(entry: dict[str, Any]) -> None:
    tool, arguments = entry["tool"], entry["arguments"]
    if tool is None or tool == "get_battery":
        assert entry["reply"] is None
        return
    outputs = {
        "set_timer": {"timer_set": True, **arguments},
        "set_alarm": {"alarm_set": True, **arguments},
        "toggle_flashlight": dict(arguments),
        "media_control": {"dispatched": True, **arguments},
    }
    call = ToolCall("c1", tool, dict(arguments))
    result = ToolResult(status="ok", output=outputs[tool])
    assert fr.template_reply(call, result) == entry["reply"]


@pytest.mark.parametrize("entry", CONTRACT["near_misses"], ids=_ids(CONTRACT["near_misses"]))
def test_near_miss_declines_on_the_phone(entry: dict[str, Any]) -> None:
    for now in ("00:00", "09:00", "13:30", "23:59"):
        assert GRAMMAR.match(entry["text"], entry.get("contacts"), now) is None, entry["text"]


@pytest.mark.parametrize("entry", CONTRACT["near_misses"], ids=_ids(CONTRACT["near_misses"]))
def test_near_miss_on_the_mac_screen(entry: dict[str, Any]) -> None:
    declined = not fr.screen_request(entry["text"])
    assert declined is entry["mac_declines"], entry["text"]
    assert declined is (not SCREEN.run(entry["text"]).passes), entry["text"]
    if not entry["mac_declines"]:
        assert entry["mac_note"], "a near miss the Mac screen passes must say why"


def test_every_near_miss_with_a_veto_word_or_extra_clause_fails_the_mac_screen() -> None:
    """The design's step-6 guard: a veto word must stop a template reply."""
    for entry in CONTRACT["near_misses"]:
        words = fr._strip_polite(fr.normalize(entry["text"]))
        vetoed = [w for w in words if w in fr.VETO_WORDS or w.endswith("n't")]
        if not vetoed:
            continue
        if set(vetoed) == {"and"}:
            # Only a duration join may let an "and" through; the note must name why.
            assert entry["mac_declines"] or "accepted limit" in entry["mac_note"], entry["text"]
        else:
            assert entry["mac_declines"], entry["text"]


def test_mac_misses_are_limited_and_named() -> None:
    passing = [e for e in CONTRACT["near_misses"] if not e["mac_declines"]]
    for entry in passing:
        assert entry["mac_note"].strip()
    # Negations carry a veto word each, so the Mac declines every one.
    assert all(e["mac_declines"] for e in CONTRACT["near_misses"] if e["category"] == "negations")
    assert all(e["mac_declines"] for e in CONTRACT["near_misses"] if e["category"] == "hedges")
    assert all(
        e["mac_declines"]
        for e in CONTRACT["near_misses"]
        if e["category"] in {"sentence_punctuation", "line_breaks"}
    )


# ---------------------------------------------------------------------------
# The grammar section
# ---------------------------------------------------------------------------


def _grammar_words() -> set[str]:
    grammar = CONTRACT["grammar"]
    words: set[str] = set()
    for intent in grammar["intents"]:
        for template in intent["templates"]:
            words |= template_words(template)
    for form in grammar["duration"]["forms"] + grammar["clock"]["forms"]:
        words |= template_words(form)
    for light in grammar["light_words"]:
        words |= set(light.split())
    words |= set(grammar["number_words"]["ones"]) | set(grammar["number_words"]["tens"])
    words |= set(grammar["units"]) - {"rule"}
    words |= {u + "s" for u in grammar["units"] if u != "rule"}
    words |= set(grammar["articles"]["words"])
    for phrase in grammar["meridiem"]["phrases"]:
        words |= set(phrase["phrase"].split())
    words |= {"oh", "noon", "midnight", "half", "quarter", "past", "to", "o'clock"}
    return words


def test_veto_list_shares_no_word_with_the_templates() -> None:
    shared = _grammar_words() & fr.VETO_WORDS
    # "and" is the one exception, allowed only in the two duration forms that name it.
    assert shared == {"and"}, shared
    for template in (t for i in CONTRACT["grammar"]["intents"] for t in i["templates"]):
        assert "and" not in template_words(template), template
    forms = CONTRACT["grammar"]["duration"]["forms"]
    assert [f for f in forms if "and" in template_words(f)] == [
        "(a | an | one) (minute | hour) and a half",
        "{count} and a half (minutes | hours)",
        "{count} (hour | hours) [and] {count} (minute | minutes)",
        "{count} (minute | minutes) [and] {count} (second | seconds)",
    ]
    assert not any(word.endswith("n't") for word in _grammar_words())


def test_veto_list_shares_no_word_with_the_replies() -> None:
    replies = CONTRACT["replies"]
    sentences = [
        replies["timer"],
        replies["alarm"],
        replies["battery"],
        replies["battery_charging"],
        replies["flashlight_on"],
        replies["flashlight_off"],
        replies["time"],
        replies["failure"],
        *replies["media"].values(),
    ]
    words = {w for s in sentences for w in fr.normalize(re.sub(r"\{[a-z_]+\}", " ", s))}
    # Replies are assistant text and never screened. "and" (the duration and charging
    # join) and the failure contraction are the only vetoed shapes in them, listed here so
    # a new reply word that collides cannot slip in unseen.
    collisions = {w for w in words if w in fr.VETO_WORDS or w.endswith("n't")}
    assert collisions == {"and", "couldn't"}, collisions
    duration_words = {w for v in replies["duration_vectors"] for w in v["text"].split()}
    assert not (duration_words - {"and"}) & fr.VETO_WORDS


def test_every_template_expands_to_whole_word_sequences_the_screen_passes() -> None:
    # A template spelled out in full must pass the shared screen, or the phone could never
    # match it; slots are replaced by plain filler words for the check.
    filler = {
        "{count}": "five",
        "{unit}": "minutes",
        "{duration}": "five minutes",
        "{clock}": "seven",
        "{light}": "flashlight",
    }
    for intent in CONTRACT["grammar"]["intents"]:
        for words in all_expansions(intent["templates"]):
            text = " ".join(filler.get(word, word) for word in words)
            assert fr.screen_request(text), text


def test_the_grammar_never_matches_a_vetoed_word() -> None:
    for intent in CONTRACT["grammar"]["intents"]:
        for words in all_expansions(intent["templates"]):
            assert not [w for w in words if w in fr.VETO_WORDS], words


# ---------------------------------------------------------------------------
# The reply vocabulary
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("vector", CONTRACT["replies"]["duration_vectors"])
def test_render_duration_vectors(vector: dict[str, Any]) -> None:
    assert fr.render_duration(vector["seconds"]) == vector["text"]


@pytest.mark.parametrize("seconds", CONTRACT["replies"]["duration_invalid_seconds"])
def test_render_duration_rejects_out_of_range(seconds: int) -> None:
    with pytest.raises(ValueError):
        fr.render_duration(seconds)


def _vector_id(vector: dict[str, Any]) -> str:
    return f"{vector['tool']}-{json.dumps(vector['output'])}-{vector.get('status', 'ok')}"[:70]


@pytest.mark.parametrize("vector", CONTRACT["replies"]["reply_vectors"], ids=_vector_id)
def test_template_reply_vectors(vector: dict[str, Any]) -> None:
    call = ToolCall("c1", vector["tool"], vector["arguments"])
    result = ToolResult(
        status=vector.get("status", "ok"),  # type: ignore[arg-type]
        output=vector["output"],
        error={"code": "x", "message": "m"} if vector.get("status", "ok") != "ok" else None,
    )
    assert fr.template_reply(call, result) == vector["reply"]


def test_reply_vectors_cover_every_covered_tool() -> None:
    tools = {v["tool"] for v in CONTRACT["replies"]["reply_vectors"]}
    assert tools >= fr.COVERED_TOOLS
    # Every reply string in the vocabulary is produced by some vector.
    produced = {v["reply"] for v in CONTRACT["replies"]["reply_vectors"]}
    for text in CONTRACT["replies"]["media"].values():
        assert text in produced
    assert {"Flashlight on.", "Flashlight off."} <= produced


def test_reply_templates_match_the_rendered_vocabulary() -> None:
    replies = CONTRACT["replies"]
    assert replies["timer"].format(duration="five minutes") == "Timer set for five minutes."
    assert replies["alarm"].format(time="7:30 AM") == "Alarm set for 7:30 AM."
    assert replies["battery"].format(level=64) == "Battery is at 64 percent."
    assert replies["battery_charging"].format(level=64) == "Battery is at 64 percent and charging."
    assert replies["time"].format(time="6:42 PM") == "It's 6:42 PM."
    assert replies["failure"].format(action="set that timer") == "I couldn't set that timer."
    assert set(replies["phone_only"]) == {"time", "failure"}


# ---------------------------------------------------------------------------
# The contact rule
# ---------------------------------------------------------------------------


def _template_literals() -> set[str]:
    words: set[str] = set()
    for intent in CONTRACT["grammar"]["intents"]:
        for template in intent["templates"]:
            words |= template_words(template)
    return words


def test_contact_rule_is_declared_in_the_contract() -> None:
    contact = CONTRACT["screen"]["contact"]
    assert contact["max_name_words"] == 2
    assert contact["rule"]
    assert len(contact["ignore_words"]) == len(set(contact["ignore_words"]))


def test_contact_ignore_words_are_template_literals_and_never_vetoed() -> None:
    ignore = set(CONTRACT["screen"]["contact"]["ignore_words"])
    assert ignore <= _template_literals(), ignore - _template_literals()
    assert not ignore & fr.VETO_WORDS


@pytest.mark.parametrize(
    ("names", "words"),
    [
        (["Happy Time Dental"], set()),
        (["The Home Depot"], set()),
        (["Five Star Pizza", "Skip"], {"skip"}),
        (["Skip Jones"], {"skip", "jones"}),
        (["The It"], set()),
        (["The Skip"], {"skip"}),
        (["Mom"], {"mom"}),
        (["Dr. Time Smith", "Time"], {"time"}),
    ],
)
def test_contact_words_apply_the_name_length_and_ignore_rules(
    names: list[str], words: set[str]
) -> None:
    assert GRAMMAR.contact_words(names) == words
