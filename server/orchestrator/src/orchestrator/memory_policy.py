# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Per-project memory sharing controls (docs/specs/memory.md section 5).

Global memory ships with one set of contract-baseline knobs, but the design makes
memory scopable per project so a user can tune, or fully switch off, how durable
memory behaves inside one project without touching another (docs/index.html
section 13: "fully user-managed ... and scopable per project so Work facts never
surface in a Home chat"). This module is that control layer.

:class:`MemoryOverrides` is the small, all-optional set a user sets on a project.
It carries exactly the five knobs the contract marks overridable per project
(spec section 5, the "Per-project override: yes" rows): the memory master switch,
the per-turn retrieval count, the similarity floor, the injection token budget,
and whether the agent may propose new memories. The deployment-wide knobs
(retention thresholds, the embedding model, Postgres ``ef_search``) are
deliberately absent: they are not per-project concerns.

The two resolutions overlay a project's overrides onto the deployment defaults.
:func:`resolve_memory_retrieval_config` produces the effective retrieval config
the recall path reads per turn; the capture side lives with the capturer as
``memory_capture.resolve_capture_config`` so this module stays free of the model
layer. An unset override means "inherit the deployment default for this project",
which is why every field defaults to ``None`` and the empty override is a no-op.

The hard scope boundary that keeps one project's memories out of another's chats
is a separate, non-negotiable mechanism (spec section 2, the vector index
pre-filter); these controls tune sharing behavior, they never widen that boundary.
"""

from __future__ import annotations

from dataclasses import dataclass, replace

from orchestrator.config import MemoryRetrievalConfig

# The persisted keys of a MemoryOverrides blob, in the order they are declared.
# Kept explicit so ``from_dict`` ignores a stray or renamed persisted key rather
# than forwarding it into the constructor and crashing on load.
_OVERRIDE_KEYS = ("enabled", "top_k", "min_similarity", "token_budget", "auto_capture")


class MemoryOverrideError(ValueError):
    """A per-project memory override carries an out-of-range value (spec 5).

    Carries a stable ``code`` so a management API can map it to the documented 422
    error envelope without matching on the message string, mirroring
    :class:`~orchestrator.memory.MemoryValidationError`.

    Arguments:
        code: Stable machine-readable error code, e.g. ``top_k_negative``.
        message: Human-readable explanation.
    """

    def __init__(self, code: str, message: str) -> None:
        """Store the code alongside the human-readable message."""
        super().__init__(message)
        self.code = code


def _require_bool(name: str, value: object) -> None:
    """Reject a non-boolean knob value (``None`` is the allowed inherit sentinel)."""
    if value is not None and not isinstance(value, bool):
        raise MemoryOverrideError(f"{name}_type", f"{name} must be a boolean")


def _require_int(name: str, value: object) -> None:
    """Reject a non-integer knob value; a bool is not accepted as an int here."""
    if value is not None and (not isinstance(value, int) or isinstance(value, bool)):
        raise MemoryOverrideError(f"{name}_type", f"{name} must be an integer")


def _require_number(name: str, value: object) -> None:
    """Reject a non-numeric knob value; a bool is not accepted as a number here."""
    if value is not None and (not isinstance(value, int | float) or isinstance(value, bool)):
        raise MemoryOverrideError(f"{name}_type", f"{name} must be a number")


@dataclass(frozen=True, slots=True)
class MemoryOverrides:
    """A project's optional overrides of the memory sharing knobs (spec 5).

    Every field is optional: ``None`` means inherit the deployment default for
    this project. Constructing (or loading) an out-of-range value raises
    :class:`MemoryOverrideError`, so an invalid override can never exist to reach
    the request path.

    Arguments:
        enabled: Override the memory master switch for this project.
        top_k: Override the maximum memories retrieved per turn.
        min_similarity: Override the normalized cosine-similarity floor in [0, 1].
        token_budget: Override the per-turn injected-memory token budget.
        auto_capture: Override whether the agent may propose memories from a turn.
    """

    enabled: bool | None = None
    top_k: int | None = None
    min_similarity: float | None = None
    token_budget: int | None = None
    auto_capture: bool | None = None

    def __post_init__(self) -> None:
        """Reject wrong-typed or out-of-range knobs before an override can persist.

        Type checks run before the range checks so a knob loaded from a corrupt
        blob, or sent as the wrong JSON type by a client, fails with a
        :class:`MemoryOverrideError` (a 422 at the API boundary) rather than a bare
        ``TypeError`` from the numeric comparison below.
        """
        _require_bool("enabled", self.enabled)
        _require_bool("auto_capture", self.auto_capture)
        _require_int("top_k", self.top_k)
        _require_int("token_budget", self.token_budget)
        _require_number("min_similarity", self.min_similarity)
        if self.top_k is not None and self.top_k < 0:
            raise MemoryOverrideError("top_k_negative", "top_k must not be negative")
        if self.min_similarity is not None and not 0.0 <= self.min_similarity <= 1.0:
            raise MemoryOverrideError(
                "min_similarity_out_of_range", "min_similarity must be within [0, 1]"
            )
        if self.token_budget is not None and self.token_budget < 0:
            raise MemoryOverrideError("token_budget_negative", "token_budget must not be negative")

    def to_dict(self) -> dict[str, object]:
        """Serialize the set knobs to a JSON-friendly blob for persistence.

        Unset (inherited) knobs are omitted so an untouched project stores ``{}``,
        matching the empty-default convention of ``tool_overrides``.

        Returns:
            A dict of only the overridden knobs.
        """
        return {key: value for key in _OVERRIDE_KEYS if (value := getattr(self, key)) is not None}

    @classmethod
    def from_dict(cls, data: dict[str, object]) -> MemoryOverrides:
        """Load overrides from a persisted blob, validating the values.

        Unknown keys are ignored rather than forwarded, so a blob written by a
        newer or older schema never crashes construction. The known values are
        validated through the constructor, so a corrupt persisted knob is caught
        on load rather than silently trusted.

        Arguments:
            data: The persisted override blob.

        Returns:
            The reconstructed overrides.

        Raises:
            MemoryOverrideError: If a known persisted value is out of range.
        """
        return cls(**{key: data[key] for key in _OVERRIDE_KEYS if key in data})


def resolve_memory_retrieval_config(
    base: MemoryRetrievalConfig, overrides: MemoryOverrides
) -> MemoryRetrievalConfig:
    """Overlay a project's retrieval overrides onto the deployment config (spec 5).

    A set knob wins for this project; an unset knob keeps the base value. The
    empty override returns the base config unchanged, so a project that has set
    nothing costs no behavior change.

    Arguments:
        base: The deployment-wide retrieval config the recall path would use.
        overrides: The owning project's overrides.

    Returns:
        The effective retrieval config for a turn in that project.
    """
    return replace(
        base,
        enabled=base.enabled if overrides.enabled is None else overrides.enabled,
        top_k=base.top_k if overrides.top_k is None else overrides.top_k,
        min_similarity=(
            base.min_similarity if overrides.min_similarity is None else overrides.min_similarity
        ),
        token_budget=(
            base.token_budget if overrides.token_budget is None else overrides.token_budget
        ),
    )
