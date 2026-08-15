# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""The eval package's public export surface imports cleanly (#379)."""

from __future__ import annotations


def test_public_exports_importable():
    from orchestrator.eval import (
        SUITE_VERSION,
        EvalReport,
        compare_models,
        load_taskset,
        render_scorecard,
        render_sweep,
        render_think_sweep,
        run_suite,
        run_sweep,
        run_think_sweep,
    )

    assert SUITE_VERSION == "v1"
    assert callable(run_suite)
    assert callable(run_sweep)
    assert callable(load_taskset)
    assert callable(render_scorecard)
    assert callable(render_sweep)
    assert callable(render_think_sweep)
    assert callable(compare_models)
    assert callable(run_think_sweep)
    assert EvalReport.__name__ == "EvalReport"


def test_public_exports_declared_in_all():
    import orchestrator.eval as pkg

    for name in (
        "run_suite",
        "run_sweep",
        "load_taskset",
        "EvalReport",
        "render_scorecard",
        "render_sweep",
        "render_think_sweep",
        "run_think_sweep",
        "compare_models",
        "render_comparison",
        "ModelComparison",
        "SUITE_VERSION",
    ):
        assert name in pkg.__all__
