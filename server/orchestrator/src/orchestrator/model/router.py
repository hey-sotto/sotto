# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Tier routing: the single place that knows model tags and the choose policy.

The ModelRouter resolves a ModelTier to a backend tag from injected configuration
and chooses a tier per turn. It is deterministic, mockable, and GPU-free: every
decision is a function of the TurnContext and the configured knobs, with no model
call. This is the one module that maps tiers to tags, so substituting a verified
backend tag is a config change with no code edit (docs/specs/agent-loop.md section
5, docs/specs/api.md section 6, docs/specs/config-and-secrets.md section 4.3).

The router never live-routes the ``edge`` tier: that tier is the phone's
on-device fallback when the link is down and never reaches the Mac. An ``edge``
request here downgrades to ``fast`` with a logged warning.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

from orchestrator.model.types import ModelTier, TurnContext

logger = logging.getLogger(__name__)

# Default routing knobs (all overridable from config). Kept deliberately dumb and
# documented, never a model call (agent-loop.md section 5).
DEFAULT_TOKEN_BUDGET = 3072
DEFAULT_HARD_TASK_MIN_CHARS = 320
DEFAULT_HARD_TASK_KEYWORDS: tuple[str, ...] = (
    "step by step",
    "explain why",
    "analyze",
    "debug",
    "prove",
    "derive",
    "refactor",
    "design a",
    "compare and contrast",
)

# A rough characters-per-token divisor for the budget heuristic. This is an
# estimate, not a real tokenizer: routing must stay deterministic and dependency
# free, and an approximate prompt size is enough to escalate large turns.
_CHARS_PER_TOKEN = 4

# Config variable names per tier, used only to name the missing variable in a
# startup error. These are env var names, not model tags, so no concrete tag is
# embedded in this module.
_TIER_ENV_VARS: dict[ModelTier, str] = {
    "fast": "SOTTO_MODEL_FAST",
    "quality": "SOTTO_MODEL_QUALITY",
    "edge": "SOTTO_MODEL_EDGE",
}

# Tiers the orchestrator can actually serve, and therefore must have tags for.
_SERVED_TIERS: tuple[ModelTier, ...] = ("fast", "quality")

# OpenAI ``model`` alias mapping (api.md section 6). Aliases decouple clients from
# backend tags; the resolved alias is echoed back so an sotto-auto decision is
# observable.
_ALIAS_TO_TIER: dict[str, ModelTier] = {
    "sotto-fast": "fast",
    "sotto-quality": "quality",
}
_TIER_TO_ALIAS: dict[ModelTier, str] = {
    "fast": "sotto-fast",
    "quality": "sotto-quality",
}
_AUTO_ALIAS = "sotto-auto"
_LOCAL_ALIAS = "sotto-local"


class MissingModelTagError(RuntimeError):
    """Raised at construction when a served tier has no tag, never substituted."""


class UnknownModelAliasError(ValueError):
    """Raised when an OpenAI ``model`` value matches no alias and no served tier."""


@dataclass(slots=True)
class AliasResolution:
    """The outcome of resolving an OpenAI ``model`` alias.

    Arguments:
        tier: The tier actually used.
        alias: The stable alias to echo back in the response ``model`` field so
            callers can observe the choice (``sotto-fast`` / ``sotto-quality``).
        tag: The resolved backend tag to send to the model client.
    """

    tier: ModelTier
    alias: str
    tag: str


class ModelRouter:
    """Resolves tiers to tags and chooses a tier per turn.

    Arguments:
        tags: Backend tag per tier, injected from config. The served tiers
            (``fast`` and ``quality``) must each carry a non-empty tag; an unset
            tag is a startup error, never a silent fallback.
        token_budget: Prompt-size threshold (in estimated tokens) above which a
            turn escalates to ``quality``.
        hard_task_min_chars: Latest-user-message length above which a turn is
            treated as a hard task and escalates to ``quality``.
        hard_task_keywords: Case-insensitive substrings that mark a hard task.

    Raises:
        MissingModelTagError: If a served tier's tag is unset or empty.
    """

    def __init__(
        self,
        tags: dict[ModelTier, str],
        *,
        token_budget: int = DEFAULT_TOKEN_BUDGET,
        hard_task_min_chars: int = DEFAULT_HARD_TASK_MIN_CHARS,
        hard_task_keywords: tuple[str, ...] = DEFAULT_HARD_TASK_KEYWORDS,
    ) -> None:
        for tier in _SERVED_TIERS:
            if not tags.get(tier):
                variable = _TIER_ENV_VARS[tier]
                raise MissingModelTagError(
                    f"model tag for tier '{tier}' is not set; "
                    f"pull it and set {variable} (no silent fallback)"
                )
        self._tags = dict(tags)
        self._token_budget = token_budget
        self._hard_task_min_chars = hard_task_min_chars
        self._hard_task_keywords = tuple(kw.lower() for kw in hard_task_keywords)
        # The single active-model override (issue #226). When set, every tier
        # resolves to this backend tag, so a user-pinned model wins over the
        # per-tier routing. None restores the normal per-tier resolution.
        self._active: str | None = None

    @property
    def active(self) -> str | None:
        """The active-model backend tag override, or None when tier routing is on."""
        return self._active

    def set_active(self, model: str | None) -> None:
        """Override every tier's tag with a single active model, or clear it.

        Picking a single active model (issue #226) makes every turn resolve to it,
        bypassing the fast/quality auto-routing; ``choose`` still runs so the echoed
        alias stays honest, but the served tag is the active model. Passing None
        restores the normal per-tier resolution.

        Arguments:
            model: The backend tag to serve for every tier, or None to restore
                per-tier routing.
        """
        self._active = model or None

    def resolve(self, tier: ModelTier) -> str:
        """Return the backend tag for a tier.

        When an active model is set (:meth:`set_active`), it wins for every tier so
        a single pinned model serves all turns; otherwise the per-tier configured
        tag is returned.

        Arguments:
            tier: The tier to resolve. The orchestrator only ever resolves served
                tiers, since ``choose`` never returns ``edge``.

        Returns:
            The active model tag when one is set, else the configured backend tag.

        Raises:
            MissingModelTagError: If no active model is set and the tier has no
                configured tag.
        """
        if self._active is not None:
            return self._active
        tag = self._tags.get(tier)
        if not tag:
            variable = _TIER_ENV_VARS.get(tier, "the model tag")
            raise MissingModelTagError(f"model tag for tier '{tier}' is not set; set {variable}")
        return tag

    def choose(self, ctx: TurnContext) -> ModelTier:
        """Choose a tier for one turn, first match wins (agent-loop.md section 5).

        Order: an explicit override is honored (downgrading ``edge`` to ``fast``);
        otherwise ``quality`` is returned when any enabled tool is high risk, or
        the assembled prompt exceeds the token budget, or the latest user message
        looks like a hard task; otherwise ``fast``.

        Arguments:
            ctx: The turn context.

        Returns:
            Either ``fast`` or ``quality``. Never ``edge``: the orchestrator does
            not live-route the on-device tier.
        """
        if ctx.tier_override is not None:
            if ctx.tier_override == "edge":
                logger.warning(
                    "edge tier requested but is never live-routed by the "
                    "orchestrator; downgrading to fast"
                )
                return "fast"
            return ctx.tier_override

        if self._has_high_risk_tool(ctx):
            return "quality"
        if self._estimate_prompt_tokens(ctx) > self._token_budget:
            return "quality"
        if self._is_hard_task(ctx):
            return "quality"
        return "fast"

    def resolve_alias(self, alias: str, ctx: TurnContext) -> AliasResolution:
        """Resolve an OpenAI ``model`` alias to a tier, echo alias, and tag.

        ``sotto-fast`` / ``sotto-quality`` map straight through; ``sotto-auto``
        runs ``choose`` and echoes the concrete alias actually used; ``sotto-local``
        is the phone's offline tier, so if it reaches the Mac it is served from
        ``fast`` with a warning and reports ``sotto-fast`` (api.md section 6).

        Arguments:
            alias: The OpenAI ``model`` value from the request.
            ctx: The turn context, used when the alias is ``sotto-auto``.

        Returns:
            The resolved tier, the alias to echo back, and the backend tag.

        Raises:
            UnknownModelAliasError: If the alias matches no known alias.
        """
        if alias == _AUTO_ALIAS:
            tier = self.choose(ctx)
            return AliasResolution(tier, _TIER_TO_ALIAS[tier], self.resolve(tier))
        if alias == _LOCAL_ALIAS:
            logger.warning(
                "sotto-local reached the orchestrator; the edge tier is "
                "phone-served, serving from fast instead"
            )
            return AliasResolution("fast", _TIER_TO_ALIAS["fast"], self.resolve("fast"))
        if alias in _ALIAS_TO_TIER:
            tier = _ALIAS_TO_TIER[alias]
            return AliasResolution(tier, alias, self.resolve(tier))
        raise UnknownModelAliasError(f"unknown model alias '{alias}'")

    def _has_high_risk_tool(self, ctx: TurnContext) -> bool:
        """True if any enabled tool carries the high risk tier."""
        return any(tool.risk == "high" for tool in ctx.enabled_tools)

    def _estimate_prompt_tokens(self, ctx: TurnContext) -> int:
        """Estimate the assembled prompt size in tokens.

        A deliberately dumb character-count estimate over the turn's textual
        inputs (history, project instructions, memories, RAG chunks, and both the
        callable tool descriptions and the disabled-tool catalog folded into the
        system prompt), divided by a fixed characters-per-token ratio. It is not a
        real tokenizer: the goal is a deterministic, dependency-free signal that
        large turns escalate to the quality tier.
        """
        chars = 0
        for message in ctx.history:
            chars += len(message.content or "")
        if ctx.project_instructions:
            chars += len(ctx.project_instructions)
        for memory in ctx.memories:
            chars += len(memory)
        for chunk in ctx.rag_chunks:
            chars += len(chunk.text)
        for tool in (*ctx.enabled_tools, *ctx.disabled_tools):
            chars += len(tool.description)
        return chars // _CHARS_PER_TOKEN

    def _is_hard_task(self, ctx: TurnContext) -> bool:
        """True if the latest user message looks hard by length or keyword."""
        text = self._latest_user_text(ctx)
        if len(text) >= self._hard_task_min_chars:
            return True
        lowered = text.lower()
        return any(keyword in lowered for keyword in self._hard_task_keywords)

    @staticmethod
    def _latest_user_text(ctx: TurnContext) -> str:
        """Return the content of the most recent user message, or empty."""
        for message in reversed(ctx.history):
            if message.role == "user":
                return message.content or ""
        return ""
