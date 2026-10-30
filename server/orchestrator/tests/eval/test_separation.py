# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

import json
from importlib.resources import files
from pathlib import Path

from orchestrator.eval.dimensions import DIMENSIONS
from orchestrator.eval.separation import (
    all_strings,
    contains_phrase,
    entity_candidates,
    load_scored_entities,
    normalize_message,
    separation_violations,
    user_texts,
    word_ngrams,
)
from orchestrator.eval.taskset import load_taskset
from orchestrator.eval.types import EvalTask


def _t(task_id: str, message: str, params: dict | None = None, **kwargs) -> EvalTask:
    return EvalTask(
        dimension="single_step",
        task_id=task_id,
        channel="text",
        user_message=message,
        params=params or {},
        **kwargs,
    )


def _all_v1_tasks() -> list[EvalTask]:
    return [task for dimension in DIMENSIONS for task in load_taskset("v1", dimension)]


def _entities_path() -> Path:
    return Path(str(files("orchestrator.eval.tasksets").joinpath("v1", "_entities.json")))


def _tuning_dir() -> Path:
    return Path(__file__).resolve().parents[2] / "eval" / "tuning" / "v1"


def test_normalize_message_lowercases_drops_apostrophes_and_collapses_runs():
    assert normalize_message(f"  It{chr(0x2019)}s Mr. O'Neil -- ok?!  ") == "its mr oneil ok"


def test_word_ngrams_over_normalized_words():
    assert word_ngrams("A b, c! d e f", 5) == {("a", "b", "c", "d", "e"), ("b", "c", "d", "e", "f")}
    assert word_ngrams("one two three four") == set()


def test_contains_phrase_is_whole_word_and_contiguous():
    assert contains_phrase("What is the Model 3 price?", "model 3")
    assert not contains_phrase("the model 30 is out", "Model 3")
    assert not contains_phrase("model then 3", "Model 3")
    assert not contains_phrase("anything", "")


def test_user_texts_and_all_strings_cover_seeded_turns_and_params():
    task = _t(
        "a",
        "now",
        {"nested": {"rubric": ["deep string"]}},
        memories=("a memory",),
        project_instructions="be brief",
        seeded_history=(
            {"role": "user", "content": "earlier user"},
            {
                "role": "assistant",
                "content": "reply",
                "tool_calls": [{"name": "set_timer", "arguments": {"label": "tea"}}],
            },
        ),
    )
    assert user_texts(task) == ["now", "earlier user"]
    strings = all_strings(task)
    for expected in ("now", "earlier user", "reply", "set_timer", "tea", "a memory"):
        assert expected in strings
    assert "be brief" in strings and "deep string" in strings


def test_normalized_equality_ignores_case_and_punctuation():
    v = separation_violations([_t("a", "Hello, there!")], [_t("s", "hello there")], [])
    assert v == ["single_step/a: same normalized message as a scored task"]


def test_four_shared_words_pass_five_fail():
    scored = [_t("s", "please set the kitchen lamp to blue now")]
    assert separation_violations([_t("a", "could you set the kitchen lamp")], scored, []) == []
    assert separation_violations([_t("a", "ok set the kitchen lamp to green")], scored, []) == [
        "single_step/a: shares a 5-word sequence with a scored message"
    ]


def test_seeded_user_turns_are_compared_too():
    scored = [_t("s", "please set the kitchen lamp to blue now")]
    tuning = [
        _t(
            "a",
            "ok",
            seeded_history=({"role": "user", "content": "set the kitchen lamp to red"},),
        )
    ]
    assert separation_violations(tuning, scored, []) == [
        "single_step/a: shares a 5-word sequence with a scored message"
    ]


def test_entity_anywhere_in_a_tuning_task_is_caught_by_whole_phrase():
    tuning = [_t("a", "What is new?", params={"judge_rubric": "mentions the Model 3"})]
    assert separation_violations(tuning, [], ["Model 3"]) == [
        "single_step/a: names a scored-suite entity"
    ]
    assert separation_violations([_t("b", "the model 30 is out")], [], ["Model 3"]) == []


def test_messages_never_quote_scored_text():
    v = separation_violations(
        [_t("a", "zq xv wr ty pl")], [_t("s", "zq xv wr ty pl mm")], ["Zorbia"]
    )
    assert v
    assert all("zq" not in m and "Zorbia" not in m for m in v)


def test_entity_candidates_skip_sentence_starts_and_i():
    task = _t(
        "a",
        'Call Priya. Then I said "hi Sam" about v2.1.0 and version 3.',
        memories=("Lives in Berlin.",),
    )
    assert entity_candidates([task]) == {"Priya", "Sam", "2.1.0", "Berlin"}


def test_entity_list_has_no_invented_entries():
    scored = _all_v1_tasks()
    data = json.loads(_entities_path().read_text())
    assert tuple(data["entities"]) == load_scored_entities()
    for e in data["entities"] + data["non_entities"]:
        assert any(contains_phrase(s, e) for t in scored for s in all_strings(t)), e


def test_every_capitalized_or_versioned_token_in_v1_is_classified():
    data = json.loads(_entities_path().read_text())
    known = {
        tok.lower() for phrase in data["entities"] + data["non_entities"] for tok in phrase.split()
    }
    assert {c for c in entity_candidates(_all_v1_tasks()) if c.lower() not in known} == set()


def test_scorer_catalog_and_writer_brief_leak_nothing():
    for path in (_tuning_dir() / "scorer-catalog.md", _tuning_dir() / "writer-brief.md"):
        pseudo = _t("doc", path.read_text())
        assert separation_violations([pseudo], _all_v1_tasks(), load_scored_entities()) == [], (
            path.name
        )
