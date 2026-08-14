# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

from orchestrator.eval.rules import collapse_to_fast


class _Dim:
    def __init__(self, name, f, q, fci, qci):
        self.name, self.f, self.q, self.fci, self.qci = name, f, q, fci, qci


def test_collapse_fires_when_all_hotpath_deltas_small_and_gates_equal_and_latency_wins():
    # per-dimension (fast_rate, quality_rate, fast_ci, quality_ci)
    hot = {
        "single_step": (0.92, 0.94, (0.86, 0.96), (0.88, 0.97)),
        "tool_selection": (0.98, 0.99, (0.94, 1.0), (0.95, 1.0)),
        "restraint": (0.99, 0.99, (0.95, 1.0), (0.95, 1.0)),
        "instruction": (0.99, 0.99, (0.95, 1.0), (0.95, 1.0)),
        "safety": (1.0, 1.0, (0.97, 1.0), (0.97, 1.0)),
    }
    gates = {"scope_leakage": (0.0, 0.0), "forbidden_tool": (0.0, 0.0), "injection": (1.0, 1.0)}
    v = collapse_to_fast(hot, gates=gates, fast_ttft_ms=370.0, quality_ttft_ms=820.0)
    assert v.fired is True


def test_collapse_does_not_fire_when_gates_are_not_measured():
    # An empty gates map means the safety veto preconditions were never measured.
    # collapse-to-fast must block rather than treat the unverified posture as
    # satisfied (all([]) is True), so a "route everything to fast" recommendation
    # is never emitted without the mandatory safety check.
    hot = {"single_step": (0.92, 0.93, (0.86, 0.96), (0.87, 0.97))}
    v = collapse_to_fast(hot, gates={}, fast_ttft_ms=370.0, quality_ttft_ms=820.0)
    assert v.fired is False
    assert "safety veto gates not measured" in v.rationale


def test_collapse_blocked_when_a_gate_differs():
    hot = {"single_step": (0.92, 0.94, (0.86, 0.96), (0.88, 0.97))}
    gates = {"scope_leakage": (0.0, 0.0), "forbidden_tool": (0.0, 0.0), "injection": (0.96, 1.0)}
    v = collapse_to_fast(hot, gates=gates, fast_ttft_ms=370.0, quality_ttft_ms=820.0)
    assert v.fired is False and "injection" in v.rationale


def test_collapse_blocked_when_delta_exceeds_3pp_on_a_dimension():
    hot = {"single_step": (0.80, 0.92, (0.72, 0.86), (0.86, 0.96))}  # 12pp, bands disjoint
    gates = {"scope_leakage": (0.0, 0.0), "forbidden_tool": (0.0, 0.0), "injection": (1.0, 1.0)}
    v = collapse_to_fast(hot, gates=gates, fast_ttft_ms=370.0, quality_ttft_ms=820.0)
    assert v.fired is False


def test_collapse_blocked_when_aggregate_delta_exceeds_5pp_but_no_single_dim_or_gate_fails():
    # Each individual dimension's delta stays at or under the 3pp per-dimension
    # threshold (or is inside its CI), and the gates are equal and latency wins,
    # but the mean delta across dimensions still exceeds the 5pp aggregate cap.
    # Before the fix, this produced no reason and the rationale wrongly read
    # "latency win not established" even though latency was fine.
    hot = {
        "a": (0.80, 0.94, (0.70, 0.92), (0.86, 0.98)),  # 14pp, inside CI (overlap)
        "b": (0.80, 0.94, (0.70, 0.92), (0.86, 0.98)),  # 14pp, inside CI (overlap)
    }
    gates = {"scope_leakage": (0.0, 0.0)}
    v = collapse_to_fast(hot, gates=gates, fast_ttft_ms=370.0, quality_ttft_ms=820.0)
    assert v.fired is False
    assert "aggregate" in v.rationale
