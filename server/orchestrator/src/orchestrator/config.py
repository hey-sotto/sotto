"""Model backend configuration.

The orchestrator reads the backend host and the model tag from the environment
so that verifying or swapping a real Gemma tag is a config change with no code
edit, per docs/specs/agent-loop.md section 12. The tags here are documented
placeholders, not verified pullable tags; the router slice will own the full
tier table. Nothing in the agent loop hardcodes a tag.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field

from orchestrator.model.router import (
    DEFAULT_HARD_TASK_KEYWORDS,
    DEFAULT_HARD_TASK_MIN_CHARS,
    DEFAULT_TOKEN_BUDGET,
)
from orchestrator.model.types import ModelTier

# Native Mac default; the Mac container variant sets OLLAMA_HOST to
# http://host.docker.internal:11434. See the deploy section of the design.
DEFAULT_OLLAMA_HOST = "http://127.0.0.1:11434"

# Placeholder fast-tier tag (agent-loop.md section 5). Substitute the verified
# tag via SOTTO_MODEL_TAG once it is known.
DEFAULT_MODEL_TAG = "gemma4:26b"

# Placeholder on-device E4B edge-tier tag (agent-loop.md section 5). The
# orchestrator never serves the edge tier live: it is the phone's offline
# fallback when the iroh link is down, so the tier exists only as a shared
# vocabulary. The tag therefore carries a documented placeholder default rather
# than being a fail-loud startup requirement like the served tiers, and is
# overridable via SOTTO_MODEL_EDGE.
DEFAULT_EDGE_TAG = "gemma4:e4b"

# Native bind defaults (config-and-secrets.md section 4.5). Loopback only: there
# is no public surface, the iroh sidecar is the sole remote path in. The
# container variants override these to 0.0.0.0:8000 through the environment.
# Never bind a Mac native run to 0.0.0.0 in the default posture.
DEFAULT_ORCH_HOST = "127.0.0.1"
DEFAULT_ORCH_PORT = 8000


@dataclass(frozen=True, slots=True)
class ModelConfig:
    """Resolved model backend configuration.

    Arguments:
        base_url: Base URL of the Ollama-compatible backend. May include a path
            prefix (for example an ``ollama-admin`` observable proxy at
            ``http://host:3000/api/proxy``); the client preserves it.
        model: Backend tag the loop sends as ModelRequest.model.
        api_key: Optional bearer token sent as ``Authorization: Bearer`` on every
            request. Empty for a direct, unauthenticated Ollama; set when the
            backend is an authenticated gateway. Read from ``SOTTO_OLLAMA_API_KEY``.
    """

    base_url: str
    model: str
    api_key: str = ""


def load_model_config() -> ModelConfig:
    """Load model configuration from the environment.

    Reads OLLAMA_HOST, SOTTO_MODEL_TAG, and the optional SOTTO_OLLAMA_API_KEY,
    falling back to the documented placeholder defaults when unset.

    Returns:
        The resolved model configuration.
    """
    return ModelConfig(
        base_url=os.environ.get("OLLAMA_HOST", DEFAULT_OLLAMA_HOST),
        model=os.environ.get("SOTTO_MODEL_TAG", DEFAULT_MODEL_TAG),
        api_key=os.environ.get("SOTTO_OLLAMA_API_KEY", ""),
    )


@dataclass(frozen=True, slots=True)
class RouterConfig:
    """Resolved tier-routing configuration injected into the ModelRouter.

    Arguments:
        tags: Backend tag per served tier, read from the environment. Unset tiers
            carry an empty tag so the router raises a clear startup error rather
            than substituting a different model.
        token_budget: Estimated-token threshold above which a turn escalates to
            the quality tier.
        hard_task_min_chars: Latest-user-message length above which a turn is a
            hard task and escalates to quality.
        hard_task_keywords: Case-insensitive substrings marking a hard task.
    """

    tags: dict[ModelTier, str]
    token_budget: int
    hard_task_min_chars: int
    hard_task_keywords: tuple[str, ...] = field(default=DEFAULT_HARD_TASK_KEYWORDS)


def load_router_config() -> RouterConfig:
    """Load tier-routing configuration from the environment.

    Reads the per-tier tags ``SOTTO_MODEL_FAST`` / ``SOTTO_MODEL_QUALITY`` /
    ``SOTTO_MODEL_EDGE`` and the routing knobs ``SOTTO_ROUTER_TOKEN_BUDGET`` /
    ``SOTTO_ROUTER_HARD_TASK_MIN_CHARS`` / ``SOTTO_ROUTER_HARD_TASK_KEYWORDS``
    (config-and-secrets.md section 4.3). The served tiers default to empty rather
    than a placeholder model: an unset served tag is a startup error in the
    router, never a silent fallback. The edge tier is never served live, so it
    carries the documented placeholder default. The knobs fall back to the
    documented router defaults.

    Returns:
        The resolved routing configuration to inject into the ModelRouter.
    """
    tags: dict[ModelTier, str] = {
        "fast": os.environ.get("SOTTO_MODEL_FAST", ""),
        "quality": os.environ.get("SOTTO_MODEL_QUALITY", ""),
        "edge": os.environ.get("SOTTO_MODEL_EDGE", DEFAULT_EDGE_TAG),
    }
    keywords_raw = os.environ.get("SOTTO_ROUTER_HARD_TASK_KEYWORDS")
    keywords = (
        tuple(kw.strip() for kw in keywords_raw.split(",") if kw.strip())
        if keywords_raw is not None
        else DEFAULT_HARD_TASK_KEYWORDS
    )
    return RouterConfig(
        tags=tags,
        token_budget=int(os.environ.get("SOTTO_ROUTER_TOKEN_BUDGET", DEFAULT_TOKEN_BUDGET)),
        hard_task_min_chars=int(
            os.environ.get("SOTTO_ROUTER_HARD_TASK_MIN_CHARS", DEFAULT_HARD_TASK_MIN_CHARS)
        ),
        hard_task_keywords=keywords,
    )


@dataclass(frozen=True, slots=True)
class ServerConfig:
    """Resolved FastAPI bind configuration.

    Arguments:
        host: Interface the orchestrator binds. Loopback in the native default.
        port: TCP port the orchestrator binds.
    """

    host: str
    port: int


def load_server_config() -> ServerConfig:
    """Load the orchestrator bind configuration from the environment.

    Reads ``SOTTO_ORCH_HOST`` and ``SOTTO_ORCH_PORT`` (config-and-secrets.md
    section 4.5), falling back to the loopback native defaults when unset. The
    default is deliberately ``127.0.0.1``: the Mac exposes no public surface and
    the iroh sidecar is the only remote path in, so a native run must never bind
    ``0.0.0.0``. The container variants set ``SOTTO_ORCH_HOST=0.0.0.0`` so the
    published port reaches the service.

    Returns:
        The resolved bind configuration.
    """
    return ServerConfig(
        host=os.environ.get("SOTTO_ORCH_HOST", DEFAULT_ORCH_HOST),
        port=int(os.environ.get("SOTTO_ORCH_PORT", DEFAULT_ORCH_PORT)),
    )
