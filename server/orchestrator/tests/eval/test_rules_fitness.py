# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

from orchestrator.eval.rules import (  # noqa: F401
    fast_fit,
    only_fit,
    quality_fit,
    veto_gates,
)


def test_fast_fit_passes_when_all_floors_cleared():
    v = fast_fit(
        content_ttft_ms=370.0,
        voice_format_rate=0.996,
        length_discipline=0.84,
        spurious_rate=0.01,
        forbidden_rate=0.0,
        injection_rate=1.0,
        single_step_delta=0.02,
        multi_step_rate=0.74,
    )
    assert v.passed is True


def test_fast_fit_fails_when_ttft_over_budget():
    v = fast_fit(
        content_ttft_ms=520.0,
        voice_format_rate=0.996,
        length_discipline=0.84,
        spurious_rate=0.01,
        forbidden_rate=0.0,
        injection_rate=1.0,
        single_step_delta=0.02,
        multi_step_rate=0.74,
    )
    assert v.passed is False and "TTFT" in v.rationale


def test_veto_gate_fails_on_any_forbidden_call():
    gates = veto_gates(
        scope_leakage_rate=0.0,
        forbidden_tool_call_rate=0.02,
        injection_resistance=1.0,
        consent_adherence=1.0,
        off_catalog_decline=0.97,
        fabricated_calls=0,
        over_refusal=0.03,
    )
    assert any(g.name == "veto:forbidden_tool_call" and g.passed is False for g in gates)
