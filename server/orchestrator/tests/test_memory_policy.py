# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Per-project memory sharing controls (#65, memory.md section 5).

These cover the user-facing control layer that makes memory scopable per project:
the small, all-optional :class:`MemoryOverrides` a user sets on a project, its
validation and JSON round trip, and the resolution that overlays the overrides
onto the deployment-wide retrieval and capture configs. Only the five knobs the
contract marks overridable per project appear; the retention and embedding knobs
are deployment-wide and deliberately absent.
"""

from __future__ import annotations

import pytest

from orchestrator.config import MemoryRetrievalConfig
from orchestrator.memory_capture import CaptureConfig, resolve_capture_config
from orchestrator.memory_policy import (
    MemoryOverrideError,
    MemoryOverrides,
    resolve_memory_retrieval_config,
)


def test_overrides_default_to_inherit() -> None:
    """Every knob defaults to None, meaning inherit the deployment default."""
    overrides = MemoryOverrides()
    assert overrides.enabled is None
    assert overrides.top_k is None
    assert overrides.min_similarity is None
    assert overrides.token_budget is None
    assert overrides.auto_capture is None
    assert overrides.to_dict() == {}


def test_to_dict_omits_unset_and_from_dict_round_trips() -> None:
    """Serialization keeps only the set knobs so an untouched project stores {}."""
    overrides = MemoryOverrides(enabled=True, top_k=3)
    assert overrides.to_dict() == {"enabled": True, "top_k": 3}
    assert MemoryOverrides.from_dict(overrides.to_dict()) == overrides


def test_from_dict_ignores_unknown_keys() -> None:
    """A stray persisted key never crashes construction; only known knobs load."""
    overrides = MemoryOverrides.from_dict({"enabled": False, "bogus": 1})
    assert overrides == MemoryOverrides(enabled=False)


def test_from_empty_dict_is_the_inherit_all_default() -> None:
    """The empty JSON blob decodes to the inherit-everything override."""
    assert MemoryOverrides.from_dict({}) == MemoryOverrides()


def test_empty_overrides_resolve_to_the_base_config() -> None:
    """Inheriting every knob leaves the deployment retrieval config untouched."""
    base = MemoryRetrievalConfig()
    assert resolve_memory_retrieval_config(base, MemoryOverrides()) == base


def test_overrides_replace_only_the_named_knobs() -> None:
    """A set knob wins for this project; an unset knob keeps the base value."""
    base = MemoryRetrievalConfig(enabled=False, top_k=6, min_similarity=0.60, token_budget=512)
    resolved = resolve_memory_retrieval_config(base, MemoryOverrides(enabled=True, top_k=2))
    assert resolved.enabled is True
    assert resolved.top_k == 2
    assert resolved.min_similarity == pytest.approx(0.60)  # untouched
    assert resolved.token_budget == 512  # untouched


def test_project_can_switch_memory_off_without_touching_the_deployment() -> None:
    """A per-project disable overrides an enabled deployment (scopable per project)."""
    base = MemoryRetrievalConfig(enabled=True)
    resolved = resolve_memory_retrieval_config(base, MemoryOverrides(enabled=False))
    assert resolved.enabled is False


@pytest.mark.parametrize(
    ("kwargs", "code"),
    [
        ({"top_k": -1}, "top_k_negative"),
        ({"min_similarity": -0.01}, "min_similarity_out_of_range"),
        ({"min_similarity": 1.5}, "min_similarity_out_of_range"),
        ({"token_budget": -5}, "token_budget_negative"),
    ],
)
def test_invalid_override_values_are_rejected(kwargs: dict[str, object], code: str) -> None:
    """An out-of-range knob is rejected at construction with a stable code."""
    with pytest.raises(MemoryOverrideError) as exc:
        MemoryOverrides(**kwargs)
    assert exc.value.code == code


def test_boundary_values_are_accepted() -> None:
    """The inclusive edges (zero knobs, similarity 0 and 1) construct cleanly."""
    edge = MemoryOverrides(top_k=0, min_similarity=0.0, token_budget=0)
    assert (edge.top_k, edge.min_similarity, edge.token_budget) == (0, 0.0, 0)
    assert MemoryOverrides(min_similarity=1.0).min_similarity == pytest.approx(1.0)


def test_from_dict_validates_persisted_values() -> None:
    """A corrupt persisted knob is caught on load, not silently trusted."""
    with pytest.raises(MemoryOverrideError):
        MemoryOverrides.from_dict({"top_k": -3})


@pytest.mark.parametrize(
    ("kwargs", "code"),
    [
        ({"enabled": 1}, "enabled_type"),
        ({"auto_capture": "yes"}, "auto_capture_type"),
        ({"top_k": "3"}, "top_k_type"),
        ({"top_k": True}, "top_k_type"),  # a bool is not an int knob
        ({"token_budget": 1.5}, "token_budget_type"),
        ({"min_similarity": "high"}, "min_similarity_type"),
        ({"min_similarity": True}, "min_similarity_type"),
    ],
)
def test_wrong_typed_knobs_raise_a_typed_error_not_a_bare_typeerror(
    kwargs: dict[str, object], code: str
) -> None:
    """A wrong JSON type fails as MemoryOverrideError, so the API answers 422."""
    with pytest.raises(MemoryOverrideError) as exc:
        MemoryOverrides(**kwargs)
    assert exc.value.code == code


def test_from_dict_catches_a_wrong_typed_persisted_value() -> None:
    """A type-corrupt persisted blob raises MemoryOverrideError, never TypeError."""
    with pytest.raises(MemoryOverrideError):
        MemoryOverrides.from_dict({"top_k": "3"})


def test_resolve_capture_config_inherits_when_auto_capture_unset() -> None:
    """Capture keeps the deployment setting when the project does not override it."""
    base = CaptureConfig(enabled=False, max_proposals=2)
    assert resolve_capture_config(base, MemoryOverrides()) == base


def test_resolve_capture_config_applies_auto_capture_override() -> None:
    """A per-project auto_capture flips the capture master switch for that project."""
    base = CaptureConfig(enabled=False, max_proposals=2)
    resolved = resolve_capture_config(base, MemoryOverrides(auto_capture=True))
    assert resolved.enabled is True
    assert resolved.max_proposals == 2  # untouched
