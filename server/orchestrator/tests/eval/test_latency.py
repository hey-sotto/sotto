# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

from orchestrator.eval.latency import SentenceSegmenter, first_closed_sentence_index


def test_segmenter_ignores_decimals_and_abbreviations():
    idx = first_closed_sentence_index("Pi is 3.14 and Dr. Smith is here today. Next.")
    text = "Pi is 3.14 and Dr. Smith is here today."
    assert idx == len(text) - 1


def test_segmenter_counts_sentences():
    seg = SentenceSegmenter()
    assert seg.count("One thing. Two things! Three?") == 3
    assert seg.count("No terminator here") == 1
    assert seg.count("") == 0
