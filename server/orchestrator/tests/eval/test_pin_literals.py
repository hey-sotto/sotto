# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors
"""Guard: the eval tests read the engine pin from code instead of hardcoding it (#53).

The pin moves on every autobump. A test that carries its own copy of the version
breaks the bump PR, so tests read `PINNED_ENGINE` (imported here, or from the loaded
script module where a test loads one) and build strings from it. The guard also
catches the regex-escaped form (`0\\.40\\.21`), which hides a plain substring check.
"""

from __future__ import annotations

import re
from pathlib import Path

from orchestrator.eval.comparison_build import PINNED_ENGINE

EVAL_TESTS = Path(__file__).resolve().parent


def test_tests_do_not_hardcode_the_pin():
    this_file = Path(__file__).resolve()
    needles = (PINNED_ENGINE, re.escape(PINNED_ENGINE), PINNED_ENGINE.replace(".", r"\."))
    offenders = [
        path.relative_to(EVAL_TESTS).as_posix()
        for path in sorted(EVAL_TESTS.rglob("*.py"))
        if path.resolve() != this_file
        and any(needle in path.read_text(encoding="utf-8") for needle in needles)
    ]
    assert offenders == [], f"hardcoded pin {PINNED_ENGINE!r} in: {offenders}"
