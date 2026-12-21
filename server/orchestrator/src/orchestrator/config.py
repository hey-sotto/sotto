# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors

"""Model backend configuration.

The orchestrator reads the backend host and the model tag from the environment
so that verifying or swapping a real Gemma tag is a config change with no code
edit, per docs/specs/agent-loop.md section 12. sotto runs one model: the app pick,
else ``SOTTO_MODEL``, else the recommended model in the packaged evaluation data.
Nothing in the agent loop hardcodes a tag.
"""

from __future__ import annotations

import logging
import os
import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from .db import default_data_dir

logger = logging.getLogger(__name__)

# Native Mac default; the Mac container variant sets OLLAMA_HOST to
# http://host.docker.internal:11434. See the deploy section of the design.
DEFAULT_OLLAMA_HOST = "http://127.0.0.1:11434"

# Model settings that no longer do anything. sotto runs one model, so the per-tier
# tags and the tier router's knobs are gone. A deployment that still sets one gets a
# startup warning naming it (see ``warn_removed_model_env_vars``), in this order.
REMOVED_MODEL_ENV_VARS: tuple[str, ...] = (
    "SOTTO_MODEL_FAST",
    "SOTTO_MODEL_QUALITY",
    "SOTTO_MODEL_EDGE",
    "SOTTO_MODEL_TAG",
    "SOTTO_ROUTER_TOKEN_BUDGET",
    "SOTTO_ROUTER_HARD_TASK_MIN_CHARS",
    "SOTTO_ROUTER_HARD_TASK_KEYWORDS",
)

# The file name of the persisted model pick (issue #226) when SOTTO_MODEL_PREFS_FILE is
# unset. It sits in the orchestrator's data directory, beside the default SQLite
# database, never under the working directory: launchd starts a service in ``/``, where
# a relative ``data/`` cannot be created.
DEFAULT_MODEL_PREFS_NAME = "model_prefs.json"

# Native STT default: the Mac recognizer service (Parakeet TDT 0.6B v2 int8 through
# sherpa-onnx, on the CPU) listens on loopback port 8001, supervised by the mac-app and
# not containerized (server/stt/CLAUDE.md). The orchestrator dials it over loopback. The
# container path points this at the whisper.cpp server instead.
DEFAULT_STT_URL = "http://127.0.0.1:8001"

# STT model tag (audio.md section 5.1, field ``model``): the recognizer's documented
# default. The recognizer accepts any tag and echoes the model it loaded, so a change
# is a config edit with no code edit. Override via SOTTO_STT_MODEL.
DEFAULT_STT_MODEL = "parakeet-tdt-0.6b-v2"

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
        model: The model named by ``SOTTO_MODEL``, or None when it is unset or
            blank. An app pick outranks it and the packaged recommendation
            stands in when both are absent.
        api_key: Optional bearer token sent as ``Authorization: Bearer`` on every
            request. Empty for a direct, unauthenticated Ollama; set when the
            backend is an authenticated gateway. Read from ``SOTTO_OLLAMA_API_KEY``.
    """

    base_url: str
    model: str | None
    api_key: str = ""


def load_model_config() -> ModelConfig:
    """Load model configuration from the environment.

    Reads OLLAMA_HOST, SOTTO_MODEL, and the optional SOTTO_OLLAMA_API_KEY.

    Returns:
        The resolved model configuration.
    """
    return ModelConfig(
        base_url=os.environ.get("OLLAMA_HOST", DEFAULT_OLLAMA_HOST),
        model=os.environ.get("SOTTO_MODEL", "").strip() or None,
        api_key=os.environ.get("SOTTO_OLLAMA_API_KEY", ""),
    )


def removed_model_env_vars(environ: Mapping[str, str] = os.environ) -> list[str]:
    """List the removed model settings that are still set.

    Arguments:
        environ: The environment to inspect.

    Returns:
        The names from ``REMOVED_MODEL_ENV_VARS`` with a non-empty value, in
        that order.
    """
    return [name for name in REMOVED_MODEL_ENV_VARS if environ.get(name)]


def warn_removed_model_env_vars(environ: Mapping[str, str] = os.environ) -> None:
    """Log one warning naming every removed model setting that is still set.

    Arguments:
        environ: The environment to inspect.
    """
    names = removed_model_env_vars(environ)
    if names:
        logger.warning(
            "ignoring removed model settings %s: sotto runs one model; "
            "pick it in the app or set SOTTO_MODEL",
            ", ".join(names),
        )


def load_model_prefs_path() -> Path:
    """Return the path to the persisted model-preferences file (issue #226).

    Reads ``SOTTO_MODEL_PREFS_FILE``, falling back to ``model_prefs.json`` in the
    orchestrator's data directory (``db.default_data_dir``), an absolute path that does
    not depend on the working directory. The file need not exist yet; it is created on
    the first write.

    Returns:
        The path to the JSON preferences file.
    """
    configured = os.environ.get("SOTTO_MODEL_PREFS_FILE")
    if configured:
        return Path(configured)
    return default_data_dir() / DEFAULT_MODEL_PREFS_NAME


def load_eval_reports_dir() -> Path:
    """Return the directory that holds the evaluation reports run on this Mac (#418).

    It sits beside the model-preferences file, so it follows ``SOTTO_MODEL_PREFS_FILE``
    and needs no setting of its own. The directory is created on the first save.

    Returns:
        The ``evaluations`` directory next to the model-preferences file.
    """
    return load_model_prefs_path().parent / "evaluations"


@dataclass(frozen=True, slots=True)
class SttConfig:
    """Resolved speech-to-text backend configuration.

    Arguments:
        base_url: Base URL of the OpenAI-compatible primary recognizer (Parakeet on
            the Mac). May carry a path prefix; the client preserves it.
        model: The default STT model tag sent when a request names none.
            Placeholder-safe (audio.md section 5.1).
        stream: Whether a raw uplink body (Ogg Opus or L16) is streamed through to the
            primary as it arrives (audio.md section 12.2). A primary that takes
            multipart only (the whisper.cpp container stack) sets this off, and the
            body is then buffered and sent as multipart.
        fallback_url: Base URL of the whisper.cpp switchover recognizer. Empty when
            no fallback is configured, which leaves a single primary in the path.
        fallback_model: The default STT model tag for the fallback recognizer.
            Placeholder-safe; only consulted when ``fallback_url`` is set.
    """

    base_url: str
    model: str
    stream: bool = True
    fallback_url: str = ""
    fallback_model: str = ""

    @property
    def has_fallback(self) -> bool:
        """Whether a whisper.cpp switchover target is configured."""
        return bool(self.fallback_url)


def load_stt_config() -> SttConfig:
    """Load speech-to-text configuration from the environment.

    Reads ``SOTTO_STT_URL`` (or ``SOTTO_STT_HOST``, the name the compose files set,
    used when the URL is unset) and ``SOTTO_STT_MODEL`` (audio.md section 5), falling
    back to the loopback native defaults when unset so a Mac install that runs the
    recognizer service locally works with no configuration. ``SOTTO_STT_STREAM=0``
    turns the streamed uplink off for a primary that takes multipart only.

    The whisper.cpp switchover is opt-in: ``SOTTO_STT_FALLBACK_URL`` arms it (for
    example a Mac install that also runs a standby whisper.cpp server), and
    ``SOTTO_STT_FALLBACK_MODEL`` names its tag, defaulting to the documented
    placeholder. With no fallback URL a single primary recognizer serves.

    Returns:
        The resolved STT configuration.
    """
    return SttConfig(
        base_url=(
            os.environ.get("SOTTO_STT_URL") or os.environ.get("SOTTO_STT_HOST") or DEFAULT_STT_URL
        ),
        model=os.environ.get("SOTTO_STT_MODEL", DEFAULT_STT_MODEL),
        stream=os.environ.get("SOTTO_STT_STREAM", "1").strip().lower()
        not in {"0", "false", "no", "off"},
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


DEFAULT_RESIDENCY_INTERVAL_S = 60.0
DEFAULT_RESIDENCY_HOLDOFF_S = 600.0
DEFAULT_KEEPWARM_INTERVAL_S = 60.0


@dataclass(frozen=True)
class ResidencyConfig:
    """How the served model is kept resident (``SOTTO_RESIDENCY_*``).

    Arguments:
        interval_s: Seconds between residency checks; 0 turns the check off.
        holdoff_s: Seconds another model must have been resident before the served
            model is loaded over it.
        keepwarm_s: Seconds after which a resident model's anchored prompt is sent
            again (the runner drops its prompt cache while idle); 0 turns it off.
    """

    interval_s: float = DEFAULT_RESIDENCY_INTERVAL_S
    holdoff_s: float = DEFAULT_RESIDENCY_HOLDOFF_S
    keepwarm_s: float = DEFAULT_KEEPWARM_INTERVAL_S


def load_residency_config(environ: Mapping[str, str] = os.environ) -> ResidencyConfig:
    """Read the ``SOTTO_RESIDENCY_*`` and ``SOTTO_KEEPWARM_INTERVAL_S`` settings.

    A missing, non-numeric, or negative value falls back to its default.

    Arguments:
        environ: The environment to read.

    Returns:
        The interval, hold-off and keep-warm period.
    """

    def read(name: str, default: float) -> float:
        try:
            value = float(environ.get(name, default))
        except ValueError:
            return default
        return value if value >= 0 else default

    return ResidencyConfig(
        interval_s=read("SOTTO_RESIDENCY_INTERVAL_S", DEFAULT_RESIDENCY_INTERVAL_S),
        holdoff_s=read("SOTTO_RESIDENCY_HOLDOFF_S", DEFAULT_RESIDENCY_HOLDOFF_S),
        keepwarm_s=read("SOTTO_KEEPWARM_INTERVAL_S", DEFAULT_KEEPWARM_INTERVAL_S),
    )


# SOTTO_LOG_LEVEL's spellings (config-and-secrets.md section 4) onto Python's levels.
# `trace` has no Python level, so it collapses to debug.
_LOG_LEVELS: dict[str, int] = {
    "trace": logging.DEBUG,
    "debug": logging.DEBUG,
    "info": logging.INFO,
    "warn": logging.WARNING,
    "warning": logging.WARNING,
    "error": logging.ERROR,
}


def load_log_level(environ: Mapping[str, str] = os.environ) -> int:
    """Read ``SOTTO_LOG_LEVEL`` as a Python logging level.

    Arguments:
        environ: The environment to read.

    Returns:
        The level, ``INFO`` when unset or unrecognized.
    """
    raw = environ.get("SOTTO_LOG_LEVEL", "").strip().lower()
    return _LOG_LEVELS.get(raw, logging.INFO)


def configure_logging(environ: Mapping[str, str] = os.environ) -> None:
    """Send the orchestrator's own log records to stderr at ``SOTTO_LOG_LEVEL``.

    Without a handler, Python prints only warnings, so the startup lines a service
    log should carry (which evaluation data was read, for one) would be dropped.
    Called by the service entry point, never at import, so tests and embedders keep
    their own logging. Calling it again replaces the handler rather than adding one.

    Arguments:
        environ: The environment to read the level from.
    """
    package_logger = logging.getLogger("orchestrator")
    for handler in list(package_logger.handlers):
        if getattr(handler, "_sotto_handler", False):
            package_logger.removeHandler(handler)
    handler = logging.StreamHandler()
    handler.setFormatter(logging.Formatter("%(levelname)s:     %(name)s: %(message)s"))
    handler._sotto_handler = True  # type: ignore[attr-defined]
    package_logger.addHandler(handler)
    package_logger.setLevel(load_log_level(environ))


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
