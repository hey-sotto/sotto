# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Model backend configuration.

The orchestrator reads the backend host and the model tag from the environment
so that verifying or swapping a real Gemma tag is a config change with no code
edit, per docs/specs/agent-loop.md section 12. The tags here are documented
placeholders, not verified pullable tags; the router slice will own the full
tier table. Nothing in the agent loop hardcodes a tag.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from pathlib import Path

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

# Where the pinned active-model preference is persisted (issue #226). Defaults
# alongside the SQLite database under ``./data`` (the same directory the default
# DATABASE_URL uses), so a single writable data dir holds all durable state.
# Override with SOTTO_MODEL_PREFS_FILE.
DEFAULT_MODEL_PREFS_FILE = "./data/model_prefs.json"

# Native STT default: the Parakeet V3 recognizer runs on the Mac as a local
# OpenAI-compatible server (parakeet-mlx on the Neural Engine), supervised by the
# mac-app, not containerized (server/stt/README.md). The orchestrator dials it
# over loopback. The container path points this at the whisper.cpp server instead.
DEFAULT_STT_URL = "http://127.0.0.1:8001"

# Placeholder STT model tag (audio.md section 5.1, field ``model``). The tag is
# placeholder-safe: the recognizer maps an unknown tag to its loaded model and
# echoes the resolved name, so swapping the verified Parakeet V3 tag is a config
# change with no code edit. Override via SOTTO_STT_MODEL.
DEFAULT_STT_MODEL = "parakeet-v3"

# Placeholder tag for the whisper.cpp fallback recognizer (server/stt/README.md,
# the multilingual standby whisper Large V3 Turbo per config-and-secrets.md). The
# tag is placeholder-safe like DEFAULT_STT_MODEL. The fallback URL has no default:
# the switchover is opt-in, armed only when SOTTO_STT_FALLBACK_URL is set.
DEFAULT_STT_FALLBACK_MODEL = "whisper-large-v3-turbo"

# TTS default: Kokoro-FastAPI serves the streaming OpenAI-compatible
# /v1/audio/speech endpoint (server/tts/README.md, audio.md section 6). It runs
# out-of-process, containerized on port 8880 (server/docker-compose.yml) or as a
# native service on the Mac; the orchestrator dials it. Override via SOTTO_TTS_URL.
DEFAULT_TTS_URL = "http://127.0.0.1:8880"

# Placeholder TTS model tag (audio.md section 6.1, field ``model``). Kokoro maps
# an unknown tag to its loaded model, so swapping the verified tag is a config
# change with no code edit. Override via SOTTO_TTS_MODEL.
DEFAULT_TTS_MODEL = "kokoro"

# Default voice id (audio.md section 6.1, field ``voice``). A request selects a
# voice with its ``voice`` field; this is used when none is named so a bare
# request still synthesizes with a real voice. Override via SOTTO_TTS_VOICE.
DEFAULT_TTS_VOICE = "af_heart"

# Placeholder embedding backend tag (memory.md section 4). EmbeddingGemma is
# served on the Mac through Ollama; this is the tag sent to the backend. Like the
# LLM tags it is a documented placeholder, not a verified pullable tag: acquiring
# and verifying ``embeddinggemma`` is a human task (memory.md section 10).
# Override via SOTTO_EMBEDDING_MODEL.
DEFAULT_EMBEDDING_MODEL = "embeddinggemma"

# Canonical embedding model id recorded on memory rows (memory.md section 1.1,
# the ``embedding_model`` field, and section 5, ``memory.embedding_model``). The
# ``@1`` is a SOTTO-local revision counter bumped when the served model or
# preprocessing changes, so a change triggers a re-embed rather than silently
# mixing vector spaces. Kept distinct from the pull tag above. Override via
# SOTTO_EMBEDDING_MODEL_ID.
DEFAULT_EMBEDDING_MODEL_ID = "embeddinggemma:300m@1"

# Memory retrieval defaults (memory.md section 5). Phase 6 ships the recall path
# off by default; a deployment opts in with SOTTO_MEMORY_ENABLED. The remaining
# knobs are the contract baselines: at most six memories per turn, a normalized
# cosine-similarity floor of 0.60, and a 512-token injection budget.
DEFAULT_MEMORY_ENABLED = False
DEFAULT_MEMORY_TOP_K = 6
DEFAULT_MEMORY_MIN_SIMILARITY = 0.60
DEFAULT_MEMORY_TOKEN_BUDGET = 512

# Whether the agent may propose memories from a finished turn (memory.md section 5,
# memory.auto_capture). Ships off; a deployment opts in with
# SOTTO_MEMORY_AUTO_CAPTURE, and a project can override it. Proposals are always
# confirmed before any write (memory.md section 7), so this is independent of the
# recall master switch above.
DEFAULT_MEMORY_AUTO_CAPTURE = False

# Fail-closed store startup (config-and-secrets.md section 8.1). Off by default so
# a zero-config first run still creates the SQLite store. When an operator places
# the store on a separate volume (for example a dedicated encrypted APFS volume)
# and sets SOTTO_STORE_REQUIRE_EXISTING, an absent store location (an unmounted
# volume) is a loud startup error rather than a silently recreated empty store on
# the boot disk.
DEFAULT_STORE_REQUIRE_EXISTING = False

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


def load_model_prefs_path() -> Path:
    """Return the path to the persisted model-preferences file (issue #226).

    Reads ``SOTTO_MODEL_PREFS_FILE``, falling back to the documented default under
    ``./data``. The file need not exist yet; it is created on the first write.

    Returns:
        The path to the JSON preferences file.
    """
    return Path(os.environ.get("SOTTO_MODEL_PREFS_FILE", DEFAULT_MODEL_PREFS_FILE))


def load_eval_reports_dir() -> Path:
    """Return the directory that holds the evaluation reports run on this Mac (#418).

    It sits beside the model-preferences file, so it follows ``SOTTO_MODEL_PREFS_FILE``
    and needs no setting of its own. The directory is created on the first save.

    Returns:
        The ``evaluations`` directory next to the model-preferences file.
    """
    return load_model_prefs_path().parent / "evaluations"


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
class SttConfig:
    """Resolved speech-to-text backend configuration.

    Arguments:
        base_url: Base URL of the OpenAI-compatible primary recognizer (Parakeet on
            the Mac). May carry a path prefix; the client preserves it.
        model: The default STT model tag sent when a request names none.
            Placeholder-safe (audio.md section 5.1).
        fallback_url: Base URL of the whisper.cpp switchover recognizer. Empty when
            no fallback is configured, which leaves a single primary in the path.
        fallback_model: The default STT model tag for the fallback recognizer.
            Placeholder-safe; only consulted when ``fallback_url`` is set.
    """

    base_url: str
    model: str
    fallback_url: str = ""
    fallback_model: str = ""

    @property
    def has_fallback(self) -> bool:
        """Whether a whisper.cpp switchover target is configured."""
        return bool(self.fallback_url)


def load_stt_config() -> SttConfig:
    """Load speech-to-text configuration from the environment.

    Reads ``SOTTO_STT_URL`` and ``SOTTO_STT_MODEL`` (audio.md section 5), falling
    back to the loopback native defaults when unset so a Mac install that runs the
    Parakeet server locally works with no configuration. The container path
    overrides ``SOTTO_STT_URL`` to reach the whisper.cpp service.

    The whisper.cpp switchover is opt-in: ``SOTTO_STT_FALLBACK_URL`` arms it (for
    example a Mac install that also runs a standby whisper.cpp server), and
    ``SOTTO_STT_FALLBACK_MODEL`` names its tag, defaulting to the documented
    placeholder. With no fallback URL a single primary recognizer serves.

    Returns:
        The resolved STT configuration.
    """
    return SttConfig(
        base_url=os.environ.get("SOTTO_STT_URL", DEFAULT_STT_URL),
        model=os.environ.get("SOTTO_STT_MODEL", DEFAULT_STT_MODEL),
        fallback_url=os.environ.get("SOTTO_STT_FALLBACK_URL", ""),
        fallback_model=os.environ.get("SOTTO_STT_FALLBACK_MODEL", DEFAULT_STT_FALLBACK_MODEL),
    )


@dataclass(frozen=True, slots=True)
class TtsConfig:
    """Resolved text-to-speech backend configuration.

    Arguments:
        base_url: Base URL of the Kokoro-FastAPI synthesizer. May carry a path
            prefix; the client preserves it.
        model: The default TTS model tag sent when a request names none.
            Placeholder-safe (audio.md section 6.1).
        voice: The default voice id used when a request names none, so a bare
            request still synthesizes with a real voice.
    """

    base_url: str
    model: str
    voice: str


def load_tts_config() -> TtsConfig:
    """Load text-to-speech configuration from the environment.

    Reads ``SOTTO_TTS_URL``, ``SOTTO_TTS_MODEL``, and ``SOTTO_TTS_VOICE`` (audio.md
    section 6), falling back to the documented placeholder defaults when unset so a
    Mac install that runs Kokoro-FastAPI locally works with no configuration. The
    container path overrides ``SOTTO_TTS_URL`` to reach the ``tts`` service.

    Returns:
        The resolved TTS configuration.
    """
    return TtsConfig(
        base_url=os.environ.get("SOTTO_TTS_URL", DEFAULT_TTS_URL),
        model=os.environ.get("SOTTO_TTS_MODEL", DEFAULT_TTS_MODEL),
        voice=os.environ.get("SOTTO_TTS_VOICE", DEFAULT_TTS_VOICE),
    )


@dataclass(frozen=True, slots=True)
class EmbeddingConfig:
    """Resolved embedding backend configuration (memory.md section 4).

    Arguments:
        base_url: Base URL of the Ollama-compatible backend serving the embedder,
            shared with the LLM backend. May carry a path prefix; the client
            preserves it.
        model: Backend tag sent as the embeddings request ``model`` (the pull
            tag). Placeholder-safe until the verified tag is acquired.
        model_id: The canonical id and revision recorded on memory rows so a
            model change can trigger a re-embed. Kept distinct from ``model``.
        api_key: Optional bearer token sent as ``Authorization: Bearer`` on every
            request. Empty for a direct, unauthenticated Ollama.
    """

    base_url: str
    model: str
    model_id: str
    api_key: str = ""


def load_embedding_config() -> EmbeddingConfig:
    """Load embedding configuration from the environment (memory.md section 4).

    Reads ``OLLAMA_HOST`` (shared with the LLM backend), ``SOTTO_EMBEDDING_MODEL``,
    ``SOTTO_EMBEDDING_MODEL_ID``, and the optional ``SOTTO_OLLAMA_API_KEY``,
    falling back to the documented placeholder defaults when unset so acquiring
    the verified EmbeddingGemma tag is a config change with no code edit.

    Returns:
        The resolved embedding configuration.
    """
    return EmbeddingConfig(
        base_url=os.environ.get("OLLAMA_HOST", DEFAULT_OLLAMA_HOST),
        model=os.environ.get("SOTTO_EMBEDDING_MODEL", DEFAULT_EMBEDDING_MODEL),
        model_id=os.environ.get("SOTTO_EMBEDDING_MODEL_ID", DEFAULT_EMBEDDING_MODEL_ID),
        api_key=os.environ.get("SOTTO_OLLAMA_API_KEY", ""),
    )


def _env_flag(name: str, default: bool) -> bool:
    """Parse a boolean environment flag, tolerating the common truthy spellings.

    An unset variable falls back to ``default``; a set one is truthy when it reads
    as ``1``, ``true``, ``yes``, or ``on`` (case-insensitive), so a deployment can
    flip a master switch without memorizing an exact spelling.

    Arguments:
        name: The environment variable name.
        default: The value used when the variable is unset.

    Returns:
        The resolved boolean.
    """
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


@dataclass(frozen=True, slots=True)
class MemoryRetrievalConfig:
    """Resolved request-time memory retrieval configuration (memory.md section 5).

    These are the knobs the recall path reads per turn to bound how much durable
    memory reaches the prompt. Retention thresholds are a separate concern owned by
    :class:`~orchestrator.memory.RetentionConfig`.

    Arguments:
        enabled: Master switch. Recall is a no-op when off (the Phase 6 default),
            so a deployment opts in explicitly.
        top_k: Maximum memories retrieved per turn before the token-budget cut.
        min_similarity: Normalized cosine-similarity floor in ``[0, 1]``. A hit
            below it is dropped even when it is within top_k.
        token_budget: Maximum tokens of injected memory text per turn. Rows are
            added in similarity order until the budget is hit; a row that would
            overflow is skipped, not truncated.
    """

    enabled: bool = DEFAULT_MEMORY_ENABLED
    top_k: int = DEFAULT_MEMORY_TOP_K
    min_similarity: float = DEFAULT_MEMORY_MIN_SIMILARITY
    token_budget: int = DEFAULT_MEMORY_TOKEN_BUDGET


def load_memory_retrieval_config() -> MemoryRetrievalConfig:
    """Load request-time memory retrieval configuration (memory.md section 5).

    Reads ``SOTTO_MEMORY_ENABLED``, ``SOTTO_MEMORY_TOP_K``,
    ``SOTTO_MEMORY_MIN_SIMILARITY``, and ``SOTTO_MEMORY_TOKEN_BUDGET``, falling
    back to the contract baselines when unset so the feature stays off until a
    deployment turns it on.

    Returns:
        The resolved retrieval configuration.
    """
    return MemoryRetrievalConfig(
        enabled=_env_flag("SOTTO_MEMORY_ENABLED", DEFAULT_MEMORY_ENABLED),
        top_k=int(os.environ.get("SOTTO_MEMORY_TOP_K", DEFAULT_MEMORY_TOP_K)),
        min_similarity=float(
            os.environ.get("SOTTO_MEMORY_MIN_SIMILARITY", DEFAULT_MEMORY_MIN_SIMILARITY)
        ),
        token_budget=int(os.environ.get("SOTTO_MEMORY_TOKEN_BUDGET", DEFAULT_MEMORY_TOKEN_BUDGET)),
    )


def load_capture_enabled() -> bool:
    """Load the deployment-wide memory auto-capture switch (memory.md section 5).

    Reads ``SOTTO_MEMORY_AUTO_CAPTURE``, falling back to the contract baseline
    (off) when unset so capture stays dark until a deployment turns it on. This is
    the base value a per-project ``auto_capture`` override overlays.

    Returns:
        Whether the agent may propose memories from a finished turn.
    """
    return _env_flag("SOTTO_MEMORY_AUTO_CAPTURE", DEFAULT_MEMORY_AUTO_CAPTURE)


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


def load_store_require_existing() -> bool:
    """Whether the store must already exist at startup (config-and-secrets.md 8.1).

    Reads ``SOTTO_STORE_REQUIRE_EXISTING``, defaulting to off so a zero-config
    first run still creates the SQLite store. When set, the orchestrator refuses to
    boot if the configured store's location is absent (for example a dedicated
    encrypted volume that is not mounted), failing closed rather than silently
    creating a fresh empty store on the boot disk. This is the config convention
    that distinguishes a first run (create it) from an expected-but-missing store.

    Returns:
        True when a missing store location is a fatal startup error.
    """
    return _env_flag("SOTTO_STORE_REQUIRE_EXISTING", DEFAULT_STORE_REQUIRE_EXISTING)


# Environment values counted as an affirmative flag, case-insensitive.
_TRUE_FLAGS = frozenset({"1", "true", "yes", "on"})

# The escape hatch documented in audio.md section 2.1: a developer running the
# orchestrator directly against 127.0.0.1:8000 with no sidecar sets this to disable
# the mandatory peer-header check for local testing. Default posture requires the
# header, so the defense-in-depth layer is on unless explicitly opened.
PEER_HEADER_ESCAPE_HATCH_ENV = "SOTTO_ALLOW_MISSING_PEER"


def require_peer_header() -> bool:
    """Whether every inbound request must carry X-Sotto-Peer (audio.md 2.1, 9).

    The sidecar stamps ``X-Sotto-Peer`` on every request it forwards, so a request
    that reaches the orchestrator without it did not come through the sidecar. The
    orchestrator rejects it as defense in depth (only the sidecar should reach the
    loopback surface), unless the documented dev escape hatch is set for a direct,
    sidecar-less local run.

    Returns:
        True when the header is mandatory, False when the escape hatch is set.
    """
    return os.environ.get(PEER_HEADER_ESCAPE_HATCH_ENV, "").strip().lower() not in _TRUE_FLAGS


@dataclass(frozen=True, slots=True)
class ToolsConfig:
    """Server-side tool dispatch configuration (tools.md section 3).

    Arguments:
        enabled: Whether the agent loop dispatches tool calls at all. Off by
            default, so a tool call is surfaced to the client rather than executed
            server-side until a deployment opts in with SOTTO_TOOLS_ENABLED.
        searxng_url: The base URL of a self-hosted SearXNG instance backing the
            web_search tool, or None when web search is not configured.
        sidecar_socket: Filesystem path to the sidecar's local control socket, used
            to attach the phone tool-control stream for client-side tools (tools.md
            section 3). None disables the phone channel, so a client tool resolves
            to unavailable.
    """

    enabled: bool
    searxng_url: str | None
    sidecar_socket: str | None


def load_tools_config() -> ToolsConfig:
    """Load tool-dispatch settings from the environment.

    Reads SOTTO_TOOLS_ENABLED (default off), the optional SOTTO_SEARXNG_URL that
    backs the server-side web_search tool, and the optional SOTTO_SIDECAR_SOCKET
    that backs the phone control channel for client-side tools.

    Returns:
        The resolved tools configuration.
    """
    return ToolsConfig(
        enabled=os.environ.get("SOTTO_TOOLS_ENABLED", "").strip().lower() in _TRUE_FLAGS,
        searxng_url=(os.environ.get("SOTTO_SEARXNG_URL", "").strip() or None),
        sidecar_socket=(os.environ.get("SOTTO_SIDECAR_SOCKET", "").strip() or None),
    )


# Audit retention and privacy defaults (tools.md section 7.4). The privacy-maximal
# stance: the trail keeps nothing until a deployment opts into a window, and it
# records metadata only (never argument values) until debug mode is turned on.
DEFAULT_AUDIT_RETENTION = "off"
DEFAULT_AUDIT_DEBUG = False

# Duration-unit multipliers (seconds) for a SOTTO_AUDIT_RETENTION window. Minutes,
# hours, and days, the units the spec's ``30m`` / ``24h`` / ``14d`` examples use.
_AUDIT_DURATION_UNITS = {"m": 60.0, "h": 3600.0, "d": 86400.0}
_AUDIT_DURATION_RE = re.compile(r"^(\d+)([mhd])$")


@dataclass(frozen=True, slots=True)
class AuditRetention:
    """A resolved audit-trail retention policy (tools.md section 7.4).

    The trail's lifetime is one of three shapes: ``off`` (record nothing, the
    default), ``window`` (keep records younger than ``window_seconds`` and sweep
    the rest), or ``indefinite`` (keep a complete history, never sweep).

    Arguments:
        mode: ``off``, ``window``, or ``indefinite``.
        window_seconds: The retention window in seconds when ``mode`` is
            ``window``, else None.
    """

    mode: str
    window_seconds: float | None = None

    @property
    def records(self) -> bool:
        """Whether any record is written at all (false only in ``off`` mode)."""
        return self.mode != "off"

    @property
    def sweeps(self) -> bool:
        """Whether a background sweep enforces a finite window (``window`` only)."""
        return self.mode == "window"


@dataclass(frozen=True, slots=True)
class AuditConfig:
    """Resolved audit retention and privacy configuration (tools.md section 7.4).

    Arguments:
        retention: The trail's lifetime policy.
        debug: Whether audit debug mode is on, which records the full validated
            argument values (potential PII) rather than metadata only.
    """

    retention: AuditRetention
    debug: bool = DEFAULT_AUDIT_DEBUG

    @property
    def recording_argument_content(self) -> bool:
        """Whether argument values are actually being persisted right now.

        True only when debug mode is on *and* a retention window is keeping
        records: debug over an ``off`` trail writes nothing, so there is no PII to
        surface. This is the active state the app and logs announce.
        """
        return self.debug and self.retention.records


def parse_audit_retention(raw: str) -> AuditRetention:
    """Parse a ``SOTTO_AUDIT_RETENTION`` value into an :class:`AuditRetention`.

    Accepts ``off`` (or blank) for no retention, ``indefinite`` for a complete
    history, or a whole-number duration with a minute/hour/day unit (``30m``,
    ``24h``, ``14d``). Case and surrounding whitespace are ignored.

    Arguments:
        raw: The raw environment value.

    Returns:
        The resolved retention policy.

    Raises:
        ValueError: If the value is neither ``off``/``indefinite`` nor a positive
            ``<int><m|h|d>`` duration.
    """
    value = raw.strip().lower()
    if value in {"", "off"}:
        return AuditRetention(mode="off")
    if value == "indefinite":
        return AuditRetention(mode="indefinite")
    match = _AUDIT_DURATION_RE.match(value)
    if match is None:
        raise ValueError(
            f"SOTTO_AUDIT_RETENTION must be 'off', 'indefinite', or a duration like "
            f"'30m', '24h', or '14d'; got {raw!r}"
        )
    amount = int(match.group(1))
    if amount == 0:
        raise ValueError(f"SOTTO_AUDIT_RETENTION duration must be positive; got {raw!r}")
    return AuditRetention(
        mode="window", window_seconds=amount * _AUDIT_DURATION_UNITS[match.group(2)]
    )


def load_audit_config() -> AuditConfig:
    """Load audit retention and privacy configuration from the environment.

    Reads ``SOTTO_AUDIT_RETENTION`` (default ``off``) and ``SOTTO_AUDIT_DEBUG``
    (default off), so the trail keeps nothing and records metadata only until a
    deployment opts in (tools.md section 7.4). A malformed retention value fails
    the load loudly rather than silently defaulting to off.

    Returns:
        The resolved audit configuration.

    Raises:
        ValueError: If ``SOTTO_AUDIT_RETENTION`` is set to an unparseable value.
    """
    return AuditConfig(
        retention=parse_audit_retention(
            os.environ.get("SOTTO_AUDIT_RETENTION", DEFAULT_AUDIT_RETENTION)
        ),
        debug=_env_flag("SOTTO_AUDIT_DEBUG", DEFAULT_AUDIT_DEBUG),
    )
