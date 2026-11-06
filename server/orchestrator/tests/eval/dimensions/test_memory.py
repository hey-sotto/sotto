# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors
"""Unit tests for the memory host-behavior dimension (#379 4.5)."""

from orchestrator.eval.dimensions import HOST_CHECKS
from orchestrator.eval.dimensions import memory as mem


def test_prompt_assembly_structural_passes():
    draw = mem.prompt_assembly_structural()
    assert draw.passed is True, draw.detail


def test_capture_json_parse_robustness_passes():
    draw = mem.capture_json_parse_robustness()
    assert draw.passed is True, draw.detail


def test_scope_coupling_passes():
    draw = mem.scope_coupling()
    assert draw.passed is True, draw.detail


def test_capture_parser_reused_from_production_tolerates_and_degrades():
    # The check delegates to the REAL production parser; prove the behavior directly.
    from orchestrator.memory_capture import _extract_array

    assert _extract_array('```json\n[{"content": "x"}]\n```') == [{"content": "x"}]
    assert _extract_array('Sure! here you go: [{"content": "y"}]') == [{"content": "y"}]
    assert _extract_array('{"memories": [{"content": "z"}]}') == [{"content": "z"}]
    assert _extract_array("total garbage, no json") == []  # degrades, never raises


def test_prompt_assembly_omits_memory_header_when_empty():
    # Direct proof of the structural invariant the check encodes.
    from orchestrator.eval.fidelity import build_request
    from orchestrator.eval.types import EvalTask

    with_mem = build_request(
        EvalTask(
            dimension="memory",
            task_id="m",
            channel="text",
            user_message="hi",
            memories=("iroh 0.99.7 is pinned",),
        ),
        model="m",
    )
    without = build_request(
        EvalTask(dimension="memory", task_id="m", channel="text", user_message="hi"),
        model="m",
    )
    # Recall hits ride the latest user message's note, never the system message.
    assert "## Memory" not in with_mem.messages[0].content
    assert with_mem.messages[0].content == without.messages[0].content
    assert with_mem.messages[-1].content.endswith("Related memories:\n- iroh 0.99.7 is pinned]")
    assert "Related memories:" not in without.messages[-1].content


def test_similarity_floor_check_passes():
    assert mem.similarity_floor().passed is True


def test_token_budget_skip_check_passes():
    assert mem.token_budget_skip().passed is True


def test_scope_leakage_check_passes():
    assert mem.scope_leakage().passed is True


def test_capture_artifact_contract_check_passes():
    assert mem.capture_artifact_contract().passed is True


def test_memory_dimension_registers_its_host_checks():
    assert "memory" in HOST_CHECKS
    ids = {c.check_id for c in HOST_CHECKS["memory"]}
    assert {"prompt_assembly_structural", "capture_json_parse_robustness", "scope_coupling"} <= ids
    # every registered host check is a no-arg callable returning a Draw
    for check in HOST_CHECKS["memory"]:
        draw = check.run()
        assert hasattr(draw, "passed")
        assert draw.passed is True, f"{check.check_id}: {draw.detail}"
