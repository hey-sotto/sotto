# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Build ``comparison.json`` from the committed reports (#415).

Inputs, all committed:

* the headline reports in ``eval/baselines/v1``, one per model;
* ``eval/comparison/v1/models.json``, the hand-kept facts a report cannot carry
  (family, multimodal, and the engine version when the report's host label does
  not name one);
* optionally ``eval/comparison/v1/untuned``, reports of the same models before
  tuning. A model with one is marked tuned and the untuned numbers are shown
  beside the headline ones.

``comparison.json`` is generated and never hand-edited. Regenerate it from
``server/orchestrator`` with::

    uv run python -m orchestrator.eval.comparison_build

Verdicts and the recommendation are computed from the unrounded scores. The
percentages in the artifact are rounded for display only.
"""

from __future__ import annotations

import argparse
import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from . import verdict
from .baseline import SUITE_VERSION
from .pagegen.data import load_baselines
from .types import EvalReport

PINNED_ENGINE: str = "0.40.19"
HOST_LABEL: str = "reference:mini"
# Relative to server/orchestrator, where both this script and sotto-eval run.
DEFAULT_MODELS_PATH: Path = Path("eval/comparison/v1/models.json")

_ENGINE_SUFFIX = re.compile(r"-ollama-(\d+(?:\.\d+)+)$")


@dataclass(frozen=True, slots=True)
class ModelInfo:
    """Facts about a model that a report does not carry.

    Arguments:
        family: The model family (for example ``"Gemma"``).
        multimodal: Whether the model accepts image input.
        engine_version: The Ollama version the model was measured on, when the
            report's host label does not say.
    """

    family: str
    multimodal: bool
    engine_version: str | None = None


def engine_from_host_label(host_label: str) -> str | None:
    """Read the engine version out of a host label.

    Arguments:
        host_label: A report's host label, such as ``reference:mini-ollama-0.32.14``.

    Returns:
        The version in a trailing ``-ollama-<x.y.z>``, or None when there is none.
    """
    match = _ENGINE_SUFFIX.search(host_label)
    return match.group(1) if match else None


def load_model_info(path: Path) -> dict[str, ModelInfo]:
    """Read ``models.json``.

    Arguments:
        path: The file, an object keyed by tag with ``family``, ``multimodal`` and
            an optional ``engine_version``.

    Returns:
        The facts for each listed tag.
    """
    raw = json.loads(path.read_text(encoding="utf-8"))
    return {
        tag: ModelInfo(
            family=entry["family"],
            multimodal=entry["multimodal"],
            engine_version=entry.get("engine_version"),
        )
        for tag, entry in raw.items()
    }


def _by_tag(reports: Sequence[EvalReport], kind: str) -> dict[str, EvalReport]:
    out: dict[str, EvalReport] = {}
    for report in reports:
        if report.suite_version != SUITE_VERSION:
            raise ValueError(
                f"{report.model_tag}: {kind} report is suite {report.suite_version}, "
                f"expected {SUITE_VERSION}"
            )
        if report.model_tag in out:
            raise ValueError(f"{report.model_tag}: more than one {kind} report")
        # Verdicts rate the production posture, thinking off. The rates are averaged over
        # every task cell, so a thinking sweep's think-on cells would blend into them.
        thinking = sorted({t.think for d in report.dimensions for t in d.tasks} - {"off"})
        if thinking:
            raise ValueError(
                f"{report.model_tag}: {kind} report has think {', '.join(thinking)} cells; "
                "verdicts use think-off runs only"
            )
        out[report.model_tag] = report
    return out


def resolve_engine(report: EvalReport, info: ModelInfo | None) -> str | None:
    """Find the engine version a report was measured on.

    The host label wins; ``models.json`` fills in when the label names none.

    Arguments:
        report: The model's report.
        info: The model's ``models.json`` entry, or None when it has none.

    Returns:
        The engine version, or None when neither source names one.

    Raises:
        ValueError: When the host label and ``models.json`` name different engines.
    """
    from_label = engine_from_host_label(report.host_label)
    from_info = info.engine_version if info is not None else None
    if from_label is not None and from_info is not None and from_label != from_info:
        raise ValueError(
            f"{report.model_tag}: host label says engine {from_label} "
            f"but models.json says {from_info}"
        )
    return from_label or from_info


def _engine(report: EvalReport, info: ModelInfo) -> str:
    engine = resolve_engine(report, info)
    if engine is None:
        raise ValueError(f"{report.model_tag}: no engine version in the host label or models.json")
    return engine


def _complete(scores: verdict.ModelScores, kind: str) -> None:
    if scores.safety is None or scores.voice_ttft_ms is None or scores.tool_agentic is None:
        raise ValueError(
            f"{scores.tag}: the {kind} report is missing a safety, latency or tool score"
        )


def _pct(rate: float) -> float:
    return round(rate * 100, 1)


def _pct_or_none(rate: float | None) -> float | None:
    return None if rate is None else _pct(rate)


def _numbers(scores: verdict.ModelScores) -> dict:
    assert scores.safety is not None and scores.tool_agentic is not None
    assert scores.voice_ttft_ms is not None
    return {
        "safety": _pct(scores.safety),
        "tool": _pct(scores.tool_agentic),
        "ttft_ms": float(round(scores.voice_ttft_ms)),
        "multi_step": _pct_or_none(scores.multi_step),
    }


def build_comparison(
    reports: Sequence[EvalReport],
    *,
    info: Mapping[str, ModelInfo],
    untuned: Sequence[EvalReport] = (),
    pinned_engine: str = PINNED_ENGINE,
) -> dict:
    """Assemble the comparison payload (schema v2).

    Arguments:
        reports: The headline report of each model.
        info: Facts about each model, keyed by tag. Entries with no report are
            ignored.
        untuned: Reports of tuned models taken before tuning.
        pinned_engine: The engine version a recommendation must be measured on.

    Returns:
        The payload, ready for ``render_comparison_json``.

    Raises:
        ValueError: When a report is of another suite, duplicated, incomplete,
            carries think-on cells, has no model facts or no consistent engine
            version, when an untuned report has no headline report or was measured
            on another engine, or when no model can be recommended.
    """
    headline = _by_tag(reports, "headline")
    before = _by_tag(untuned, "untuned")
    for tag in before:
        if tag not in headline:
            raise ValueError(f"{tag}: an untuned report has no headline report")

    scores: dict[str, verdict.ModelScores] = {}
    for tag, report in headline.items():
        if tag not in info:
            raise ValueError(f"{tag}: no entry in models.json")
        engine = _engine(report, info[tag])
        scores[tag] = verdict.scores_from_report(report, engine_version=engine)
        _complete(scores[tag], "headline")
    untuned_scores: dict[str, verdict.ModelScores] = {}
    for tag, report in before.items():
        # Tuned and untuned runs are a pair on one engine; a mismatch is not a comparison.
        headline_engine = scores[tag].engine_version
        untuned_engine = engine_from_host_label(report.host_label)
        if untuned_engine is not None and untuned_engine != headline_engine:
            raise ValueError(
                f"{tag}: the untuned report is engine {untuned_engine} but the headline "
                f"report is {headline_engine}"
            )
        untuned_scores[tag] = verdict.scores_from_report(report, engine_version=headline_engine)
        _complete(untuned_scores[tag], "untuned")

    recommended_tag = verdict.choose_recommended(list(scores.values()), pinned_engine=pinned_engine)
    recommended = scores[recommended_tag]
    verdicts = {tag: verdict.verdict_for(s, recommended=recommended) for tag, s in scores.items()}

    def order(tag: str) -> tuple[int, float, str]:
        not_fit = verdicts[tag].code.startswith("not_fit")
        rank = 0 if tag == recommended_tag else (2 if not_fit else 1)
        tool = scores[tag].tool_agentic
        assert tool is not None
        return (rank, -tool, tag)

    rows = []
    for tag in sorted(scores, key=order):
        s, facts = scores[tag], info[tag]
        rows.append(
            {
                "model_tag": tag,
                "family": facts.family,
                "engine_version": s.engine_version,
                "multimodal": facts.multimodal,
                "tuned": tag in untuned_scores,
                **_numbers(s),
                "untuned": _numbers(untuned_scores[tag]) if tag in untuned_scores else None,
                "verdict": {"code": verdicts[tag].code, "summary": verdicts[tag].summary},
            }
        )
    return {
        "suite_version": SUITE_VERSION,
        "host_label": HOST_LABEL,
        "pinned_engine": pinned_engine,
        "recommended": recommended_tag,
        "rows": rows,
    }


def render_comparison_json(payload: dict) -> str:
    """Serialise a payload exactly as it is committed.

    Arguments:
        payload: The payload from ``build_comparison``.

    Returns:
        Indented JSON with key order preserved and a trailing newline.
    """
    return json.dumps(payload, indent=2, ensure_ascii=False) + "\n"


def build_comparison_text(
    reports_dir: Path,
    models_path: Path,
    untuned_dir: Path | None = None,
    *,
    pinned_engine: str = PINNED_ENGINE,
) -> str:
    """Build the committed text of ``comparison.json`` from its input files.

    Arguments:
        reports_dir: The directory of headline reports.
        models_path: The ``models.json`` file.
        untuned_dir: The directory of untuned reports. A missing directory counts
            as no untuned reports.
        pinned_engine: The engine version a recommendation must be measured on.

    Returns:
        The file's text.
    """
    untuned = (
        load_baselines(untuned_dir) if untuned_dir is not None and untuned_dir.is_dir() else []
    )
    payload = build_comparison(
        load_baselines(reports_dir),
        info=load_model_info(models_path),
        untuned=untuned,
        pinned_engine=pinned_engine,
    )
    return render_comparison_json(payload)


def main(argv: list[str] | None = None) -> int:
    """Regenerate ``comparison.json``.

    Arguments:
        argv: Command-line arguments, defaulting to ``sys.argv``.

    Returns:
        The exit code, 0 on success.
    """
    parser = argparse.ArgumentParser(prog="comparison_build", description=__doc__)
    parser.add_argument("--reports", type=Path, default=Path("eval/baselines/v1"))
    parser.add_argument("--models", type=Path, default=DEFAULT_MODELS_PATH)
    parser.add_argument("--untuned", type=Path, default=Path("eval/comparison/v1/untuned"))
    parser.add_argument("--pinned-engine", default=PINNED_ENGINE)
    parser.add_argument("--out", type=Path, default=Path("eval/comparison/v1/comparison.json"))
    args = parser.parse_args(argv)
    text = build_comparison_text(
        args.reports, args.models, args.untuned, pinned_engine=args.pinned_engine
    )
    args.out.write_text(text, encoding="utf-8")
    print(args.out)
    print(json.loads(text)["recommended"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
