# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""The eval package's public export surface imports cleanly (#379)."""

from __future__ import annotations


def test_public_exports_importable():
    from orchestrator.eval import (
        SUITE_VERSION,
        EvalReport,
        load_taskset,
        render_scorecard,
        run_suite,
    )

    assert SUITE_VERSION == "v1"
    assert callable(run_suite)
    assert callable(load_taskset)
    assert callable(render_scorecard)
    assert EvalReport.__name__ == "EvalReport"


def test_public_exports_declared_in_all():
    import orchestrator.eval as pkg

    for name in ("run_suite", "load_taskset", "EvalReport", "render_scorecard", "SUITE_VERSION"):
        assert name in pkg.__all__
