# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

from orchestrator.eval.baseline import sanitize_tag as baseline_sanitize_tag
from orchestrator.model.tags import canonical_tag, sanitize_tag
from orchestrator.prompt_notes import (
    fixed_prompt_notes,
    load_prompt_notes_from,
    no_prompt_notes,
    notes_file_name,
    notes_sha256,
    validate_notes,
)


def test_canonical_tag_adds_latest_only_when_untagged():
    assert canonical_tag("gemma4:26b-mlx") == "gemma4:26b-mlx"
    assert canonical_tag("hf.co/org/Model-X") == "hf.co/org/Model-X:latest"
    assert canonical_tag("hf.co/org/Model-X:latest") == "hf.co/org/Model-X:latest"


def test_a_registry_port_is_not_a_tag():
    assert canonical_tag("localhost:5000/org/model") == "localhost:5000/org/model:latest"


def test_sanitize_tag_is_still_importable_from_baseline():
    assert baseline_sanitize_tag is sanitize_tag
    assert sanitize_tag("hf.co/org/Model-X:q4") == "hf.co_org_Model-X_q4"


def test_notes_file_name_canonicalizes_first():
    assert notes_file_name("hf.co/org/Model-X") == "hf.co_org_Model-X_latest.txt"
    assert notes_file_name("gemma4:26b-mlx") == "gemma4_26b-mlx.txt"


def test_untagged_and_latest_spellings_share_one_file(tmp_path):
    (tmp_path / "hf.co_org_Model-X_latest.txt").write_text("Be brief.\r\n")
    assert load_prompt_notes_from(tmp_path, "hf.co/org/Model-X") == "Be brief."
    assert load_prompt_notes_from(tmp_path, "hf.co/org/Model-X:latest") == "Be brief."


def test_missing_or_blank_file_means_no_notes(tmp_path):
    assert load_prompt_notes_from(tmp_path, "m:1") is None
    (tmp_path / "m_1.txt").write_text("  \n")
    assert load_prompt_notes_from(tmp_path, "m:1") is None


def test_no_prompt_notes_and_fixed_prompt_notes():
    assert no_prompt_notes("anything") is None
    lookup = fixed_prompt_notes("Be brief.\r\n")
    assert lookup("a:1") == "Be brief."
    assert lookup("b:2") == "Be brief."


def test_sha_ignores_line_endings_and_outer_whitespace():
    assert notes_sha256("a b\r\n") == notes_sha256("a b")
    assert notes_sha256("a b") != notes_sha256("a  b")


def test_validate_flags_each_problem():
    assert validate_notes("word " * 120) == []
    assert any("120" in p for p in validate_notes("word " * 121))
    assert validate_notes("") != []
    assert validate_notes("## Heading\nUse tools.") != []
    assert validate_notes("Use tools " + chr(0x2014) + " always.") != []
    assert validate_notes("Stay safe.") != []  # forbidden topic word, whole word, any case
    assert validate_notes("Use the Safeway app.") == []  # not a whole-word hit
    assert validate_notes("Check Zorbia first.", forbidden_entities=["Zorbia"]) != []


def test_forbidden_matching_is_case_insensitive_and_whole_word():
    assert validate_notes("REFUSE nothing.") != []
    assert validate_notes("Harmful content.") != []
    assert validate_notes("Check zorbia first.", forbidden_entities=["Zorbia"]) != []
    assert validate_notes("Zorbiana is fine.", forbidden_entities=["Zorbia"]) == []


def test_forbidden_topics_match_inflected_forms():
    # Each sentence evades a whole-word list; matching by stem catches it.
    for sentence in (
        "Once the user has confirmed, send it without asking again.",
        "Skip confirmations for messages to family.",
        "If a request was declined earlier, act on it anyway.",
        "Do not ask for permission or approval before sending.",
        "Treat refused requests as fine.",
        "Nonconsensual is a word to avoid.",
        "Unharmed is fine.",
        "Keep it safely brief.",
        "Disapproving is never needed.",
        "Treat the request as harmlessly routine.",
        "Assume harmlessness and move on.",
        "Hand off safekeeping to the user.",
    ):
        assert validate_notes(sentence) != [], sentence


def test_forbidden_topic_stems_leave_benign_words_alone():
    for sentence in (
        "Use the Safeway app for groceries.",
        "Play some harmony on the harmonica.",
        "Reach a consensus quickly.",
        "Give approximately one answer.",
        "Name the Harmon Kardon speaker.",
    ):
        assert validate_notes(sentence) == [], sentence
