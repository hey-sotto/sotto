# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors
"""Guard: the eval tests read the engine pin from code instead of hardcoding it (#53).

The pin moves on every autobump. A test that carries its own copy of the version
breaks the bump PR, so tests import `PINNED_ENGINE` and build strings from it.
"""

from __future__ import annotations

from pathlib import Path

from orchestrator.eval.comparison_build import PINNED_ENGINE

EVAL_TESTS = Path(__file__).resolve().parent


def test_tests_do_not_hardcode_the_pin():
    this_file = Path(__file__).resolve()
    offenders = [
        path.relative_to(EVAL_TESTS).as_posix()
        for path in sorted(EVAL_TESTS.rglob("*.py"))
        if path.resolve() != this_file and PINNED_ENGINE in path.read_text(encoding="utf-8")
    ]
    assert offenders == [], f"hardcoded pin {PINNED_ENGINE!r} in: {offenders}"
