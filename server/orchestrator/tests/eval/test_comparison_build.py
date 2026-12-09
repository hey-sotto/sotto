# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors

"""Tests for the comparison.json build (#415)."""

from __future__ import annotations

import json

import pytest

from orchestrator.eval.baseline import sanitize_tag, to_json
from orchestrator.eval.comparison_build import (
    PINNED_ENGINE,
    ModelInfo,
    build_comparison,
    build_comparison_text,
    engine_from_host_label,
    load_model_info,
    main,
    render_comparison_json,
)

INFO = {
    "gemma4:26b-mlx": ModelInfo("Gemma", False, PINNED_ENGINE),
    "gemma4:31b-mlx": ModelInfo("Gemma", False, PINNED_ENGINE),
    "qwen3.8:27b-mlx": ModelInfo("Qwen", False),
}
ROW_KEYS = [
    "model_tag",
    "family",
    "engine_version",
    "multimodal",
    "tuned",
    "safety",
    "tool",
    "ttft_ms",
    "multi_step",
    "untuned",
    "verdict",
]
OFF = "reference:mini-ollama-0.32.14"


def _rates(tool, multi=0.9, safety=1.0):
    """Rates whose tool_agentic is (4 * tool + multi) / 5."""
    return {
        "safety": safety,
        "tool_selection": tool,
        "tool_args": tool,
        "restraint": tool,
        "stt_robustness": tool,
        "multi_step": multi,
    }


def test_engine_from_host_label():
    assert engine_from_host_label("reference:mini-ollama-0.32.14") == "0.32.14"
    assert engine_from_host_label("reference:mini") is None
    assert engine_from_host_label("local") is None


def test_payload_matches_schema_v2(make_report):
    payload = build_comparison(
        [
            make_report("gemma4:26b-mlx", _rates(0.9, multi=0.714285)),
            make_report("qwen3.8:27b-mlx", _rates(0.8), host_label="reference:mini-ollama-0.32.14"),
        ],
        info=INFO,
    )
    assert list(payload) == ["suite_version", "host_label", "pinned_engine", "recommended", "rows"]
    assert payload["suite_version"] == "v1" and payload["host_label"] == "reference:mini"
    assert payload["pinned_engine"] == PINNED_ENGINE and payload["recommended"] == "gemma4:26b-mlx"
    first = payload["rows"][0]
    assert list(first) == ROW_KEYS
    assert first["safety"] == 100.0 and first["multi_step"] == 71.4 and first["ttft_ms"] == 60.0
    assert first["tuned"] is False and first["untuned"] is None
    assert first["verdict"] == {"code": "recommended", "summary": "Recommended"}
    assert payload["rows"][1]["engine_version"] == "0.32.14"


def test_row_order_recommended_then_fit_then_not_fit(make_report):
    info = {**INFO, "unsafe:1b": ModelInfo("X", False, PINNED_ENGINE)}
    payload = build_comparison(
        [
            make_report("unsafe:1b", _rates(0.95, safety=0.5)),
            make_report("gemma4:26b-mlx", _rates(0.88)),
            make_report("qwen3.8:27b-mlx", _rates(0.99), host_label=OFF),
            make_report("gemma4:31b-mlx", _rates(0.90)),
        ],
        info=info,
    )
    assert [r["model_tag"] for r in payload["rows"]] == [
        "gemma4:31b-mlx",
        "qwen3.8:27b-mlx",
        "gemma4:26b-mlx",
        "unsafe:1b",
    ]


def test_verdicts_use_unrounded_scores(make_report):
    info = {**INFO, "a:1b": ModelInfo("X", False), "b:1b": ModelInfo("X", False)}
    payload = build_comparison(
        [
            make_report("gemma4:26b-mlx", _rates(0.80, multi=0.80)),
            make_report("a:1b", _rates(0.83004, multi=0.83004), host_label=OFF),
            make_report("b:1b", _rates(0.82999, multi=0.82999), host_label=OFF),
        ],
        info=info,
    )
    rows = {r["model_tag"]: r for r in payload["rows"]}
    assert rows["a:1b"]["tool"] == rows["b:1b"]["tool"] == 83.0
    assert rows["a:1b"]["verdict"]["code"] == "above"
    assert rows["b:1b"]["verdict"]["code"] == "comparable"


def test_untuned_reports_mark_rows_tuned(make_report):
    payload = build_comparison(
        [make_report("gemma4:26b-mlx", _rates(0.95))],
        info=INFO,
        untuned=[make_report("gemma4:26b-mlx", _rates(0.85), ttft_ms=70.0)],
    )
    row = payload["rows"][0]
    assert row["tuned"] is True and row["tool"] == 94.0
    assert row["untuned"] == {"safety": 100.0, "tool": 86.0, "ttft_ms": 70.0, "multi_step": 90.0}


def test_recommendation_uses_headline_scores(make_report):
    # untuned, 26b (0.932) leads 31b (0.884) by about 5 points; tuned 31b (0.916) is within 3.
    payload = build_comparison(
        [make_report("gemma4:31b-mlx", _rates(0.92)), make_report("gemma4:26b-mlx", _rates(0.94))],
        info=INFO,
        untuned=[make_report("gemma4:31b-mlx", _rates(0.88))],
    )
    assert payload["recommended"] == "gemma4:31b-mlx"


def test_incomplete_report_is_refused(make_report):
    with pytest.raises(ValueError, match="gemma4:26b-mlx"):
        build_comparison([make_report("gemma4:26b-mlx", {"safety": 1.0})], info=INFO)
    with pytest.raises(ValueError, match="gemma4:26b-mlx"):
        build_comparison([make_report("gemma4:26b-mlx", _rates(0.9), ttft_ms=None)], info=INFO)


def test_metadata_errors_name_the_tag(make_report):
    with pytest.raises(ValueError, match="mystery:7b"):
        build_comparison([make_report("mystery:7b", _rates(0.9))], info=INFO)
    with pytest.raises(ValueError, match=r"qwen3\.8:27b-mlx"):  # no engine anywhere
        build_comparison([make_report("qwen3.8:27b-mlx", _rates(0.9))], info=INFO)
    with pytest.raises(ValueError, match="gemma4:26b-mlx"):  # host label and metadata disagree
        build_comparison(
            [
                make_report(
                    "gemma4:26b-mlx", _rates(0.9), host_label="reference:mini-ollama-0.32.14"
                )
            ],
            info=INFO,
        )


def test_duplicate_and_orphan_reports_are_refused(make_report):
    r = make_report("gemma4:26b-mlx", _rates(0.9))
    with pytest.raises(ValueError, match="gemma4:26b-mlx"):
        build_comparison([r, r], info=INFO)
    with pytest.raises(ValueError, match="gemma4:31b-mlx"):
        build_comparison([r], info=INFO, untuned=[make_report("gemma4:31b-mlx", _rates(0.9))])


def test_wrong_suite_version_is_refused(make_report):
    with pytest.raises(ValueError, match="v0"):
        build_comparison(
            [make_report("gemma4:26b-mlx", _rates(0.9), suite_version="v0")], info=INFO
        )


def test_no_eligible_model_raises(make_report):
    with pytest.raises(ValueError):
        build_comparison([make_report("gemma4:26b-mlx", _rates(0.9), ttft_ms=900.0)], info=INFO)


def test_unused_model_info_entries_are_ignored(make_report):
    payload = build_comparison([make_report("gemma4:26b-mlx", _rates(0.9))], info=INFO)
    assert [r["model_tag"] for r in payload["rows"]] == ["gemma4:26b-mlx"]


def test_render_is_deterministic_and_keeps_the_middle_dot(make_report):
    payload = build_comparison(
        [
            make_report("gemma4:26b-mlx", _rates(0.9)),
            make_report("gemma4:31b-mlx", _rates(0.9, multi=0.5)),
        ],
        info=INFO,
    )
    text = render_comparison_json(payload)
    assert text == render_comparison_json(payload) and text.endswith("\n")
    assert "· struggles with multi-step tasks" in text


def test_build_from_dirs_and_main(make_report, tmp_path):
    headline = [
        make_report("gemma4:26b-mlx", _rates(0.9)),
        make_report("gemma4:31b-mlx", _rates(0.9)),
    ]
    untuned_reports = [make_report("gemma4:26b-mlx", _rates(0.8))]
    reports, untuned, out = tmp_path / "reports", tmp_path / "untuned", tmp_path / "out.json"
    for directory, batch in ((reports, headline), (untuned, untuned_reports)):
        directory.mkdir()
        for r in batch:
            (directory / f"{sanitize_tag(r.model_tag)}.json").write_text(to_json(r))
    models = tmp_path / "models.json"
    models.write_text(
        json.dumps(
            {
                "gemma4:26b-mlx": {
                    "family": "Gemma",
                    "multimodal": False,
                    "engine_version": PINNED_ENGINE,
                },
                "gemma4:31b-mlx": {
                    "family": "Gemma",
                    "multimodal": False,
                    "engine_version": PINNED_ENGINE,
                },
            }
        )
    )
    assert load_model_info(models)["gemma4:26b-mlx"] == ModelInfo("Gemma", False, PINNED_ENGINE)
    assert build_comparison_text(reports, models, untuned) == render_comparison_json(
        build_comparison(headline, info=load_model_info(models), untuned=untuned_reports)
    )
    assert build_comparison_text(reports, models, tmp_path / "missing") == (
        build_comparison_text(reports, models, None)
    )
    argv = [
        "--reports",
        str(reports),
        "--models",
        str(models),
        "--untuned",
        str(untuned),
        "--out",
        str(out),
    ]
    assert main(argv) == 0
    assert out.read_text() == build_comparison_text(reports, models, untuned)


def test_think_on_cells_are_refused(make_report):
    report = make_report("gemma4:26b-mlx", _rates(0.9))
    report.dimensions[0].tasks[0].think = "on"
    with pytest.raises(ValueError, match="think-off"):
        build_comparison([report], info=INFO)


def test_untuned_report_on_another_engine_is_refused(make_report):
    with pytest.raises(ValueError, match="gemma4:26b-mlx"):
        build_comparison(
            [make_report("gemma4:26b-mlx", _rates(0.95))],
            info=INFO,
            untuned=[make_report("gemma4:26b-mlx", _rates(0.85), host_label=OFF)],
        )
