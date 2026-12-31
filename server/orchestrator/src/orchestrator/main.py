# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors

"""FastAPI application for the sotto orchestrator.

Exposes an OpenAI-compatible surface:

- GET  /health                 Liveness and version probe. Never touches the
                               model backend, so it answers even when the engine
                               is down.
- GET  /health/ready           Readiness probe. Reports whether the model backend
                               is actually usable via ``ModelClient.health()``.
- POST /v1/chat/completions    Chat completion endpoint. Runs the conversation
                               through the agent loop against the configured
                               model backend.

The agent loop, model backend, and chat/project store are wired through
dedicated modules so the HTTP layer stays thin. The model client is provided via
a FastAPI dependency so tests can override it with an in-process fake.

Authentication is the iroh peer identity, not an HTTP concern. The Mac's sidecar
admits an inbound iroh connection only if the dialing peer's public key is in the
trust store (``SOTTO_TRUST_STORE``), dropping anyone else before a single HTTP
byte is read (transport.md section 5.2, api.md section 3.1). Every request that
reaches this app is therefore from a trusted peer by construction, so the
orchestrator requires no ``Authorization`` header, validates none, and never
returns a 401/403 for one. Introducing a bearer-token scheme here would add a
secret to manage for no security gain (config-and-secrets.md section 5); do not
add one.

As defense in depth, the ``enforce_peer_header`` middleware fails closed on any
request that did not arrive through the sidecar: the sidecar stamps every
forwarded request with ``X-Sotto-Peer``, so a request on the loopback surface
without it is rejected with a 403 (audio.md sections 2.1 and 9). The documented
``SOTTO_ALLOW_MISSING_PEER`` escape hatch opens this for a direct, sidecar-less
local run.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import functools
import hmac
import logging
import re
import threading
import time
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass
from typing import Any, cast

from fastapi import Depends, FastAPI, Header, Request, Response
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field, StrictBool
from starlette.types import Receive, Scope, Send

from orchestrator import crypto, key_rotation, models_rest, panic, unlock_check
from orchestrator.__about__ import __version__
from orchestrator.activity import ActivityCollector, item_from_wire, item_to_wire, served_item
from orchestrator.agent import (
    _DEFAULT_ASSEMBLER,
    LEDGER_STATUSES,
    current_turn_now,
    forget_turn_notes,
    run_agent_turn,
    run_agent_turn_buffered,
    turn_notes_generation,
)
from orchestrator.audio import get_stt_client, stt_available
from orchestrator.audio import router as audio_router
from orchestrator.audio_contract import PEER_HEADER
from orchestrator.audit import AuditLog, MetadataScrubbingAuditLog, ToolInvocation
from orchestrator.audit_rest import router as audit_router
from orchestrator.background_work import (
    background_work,
    store_call,
    store_locked,
    wait_store_calls,
)
from orchestrator.chat_organization import (
    NOTES_SESSION_GAP_S,
    PROMOTE_AFTER_USER_TURNS,
    WAKE_ORIGIN,
    needs_notes_session,
)
from orchestrator.chat_titles import (
    PendingTitle,
    fallback_title,
    generate_title,
    pending_titles,
)
from orchestrator.config import (
    ResidencyConfig,
    configure_logging,
    load_audit_config,
    load_capture_enabled,
    load_embedding_config,
    load_memory_retrieval_config,
    load_model_config,
    load_model_prefs_path,
    load_residency_config,
    load_server_config,
    load_tools_config,
    require_peer_header,
    warn_removed_model_env_vars,
)
from orchestrator.embedding import OllamaEmbedder
from orchestrator.errors import APIError, error_body, install_error_handlers
from orchestrator.eval.autobump.cli import STATE_DIR_NAME as AUTOBUMP_STATE_DIR
from orchestrator.eval.autobump.state import StateCorruptError, StateStore, default_state_dir
from orchestrator.eval.baseline import SUITE_VERSION
from orchestrator.eval.packaged import (
    PackagedComparison,
    eval_data_dir,
    load_comparison,
    recommended_tag,
)
from orchestrator.eval_rest import router as eval_router
from orchestrator.lazy import Lazy
from orchestrator.local_turns import (
    LocalTurnRequest,
    LocalTurnResponse,
    clamp_occurred_at,
)
from orchestrator.memory import MemoryStore, RetentionConfig
from orchestrator.memory_capture import (
    CaptureConfig,
    proposals_to_artifact,
    propose_memories,
    resolve_capture_config,
)
from orchestrator.memory_policy import MemoryOverrides, resolve_memory_retrieval_config
from orchestrator.memory_rest import router as memory_router
from orchestrator.memory_retrieval import MemoryRetriever
from orchestrator.model.backends.ollama import (
    ModelBackendError,
    OllamaModelClient,
    is_resident,
)
from orchestrator.model.types import (
    ActivityItem,
    ActivityUpdate,
    AssistantTextDelta,
    ModelClient,
    ModelEvent,
    ModelMessage,
    ModelRequest,
    ToolCall,
    ToolResult,
    TurnCompleted,
    TurnContext,
)
from orchestrator.model_prefs import ModelPrefs, resolve_selected_model
from orchestrator.model_usage import ModelLease, model_usage
from orchestrator.models_rest import (
    ModelManagementClient,
    cancel_pending_anchors,
    cancel_pending_releases,
    finish_pin,
    pin_failure_code,
    pin_status,
    record_pin,
)
from orchestrator.models_rest import router as models_router
from orchestrator.note_extraction import ExtractionScheduler, extract_chat, extraction_loop
from orchestrator.project_notes import render_notes_block
from orchestrator.prompt_anchor import anchor_prompt_cache as send_prompt_anchor
from orchestrator.prompt_anchor import warm_key
from orchestrator.rest import router as rest_router
from orchestrator.schemas import (
    SERVED_MODEL_ALIAS,
    ActivityItemOut,
    ChatCompletionChoice,
    ChatCompletionRequest,
    ChatCompletionResponse,
    ChatMessage,
    Usage,
)
from orchestrator.search import SearxngBackend, web_search_executor
from orchestrator.sidecar import SidecarClient
from orchestrator.sql_audit import build_audit_log
from orchestrator.sql_memory import build_memory_store
from orchestrator.sql_store import build_store
from orchestrator.sse import sse_chat_stream
from orchestrator.store import (
    ChatOrigin,
    ChatStore,
    Message,
    PeerCaps,
    Project,
    StoreBusy,
    TurnReply,
    TurnToolCall,
)
from orchestrator.stt.types import SttClient
from orchestrator.sync import Change
from orchestrator.sync_acceptor import SyncAcceptor
from orchestrator.sync_engine import SyncHub
from orchestrator.sync_store import SyncStore, build_sync_store
from orchestrator.tool_dispatch import ServerToolFn, SidecarToolDispatcher
from orchestrator.tools import TOOL_REGISTRY, effective_enabled
from orchestrator.tools_channel import SidecarControlChannel, iterate_in_turn_scope, turn_scope
from orchestrator.turn_gate import TurnGate
from orchestrator.turn_tools import apply_turn_tools, normalize_peer
from orchestrator.vector_index import build_vector_index
from orchestrator.voice import router as voice_router

logger = logging.getLogger(__name__)

# Retention thresholds and the sweep cadence for the background sweeper. The
# contract defaults (memory.md sections 3, 5) stand until a deployment tunes them.
_RETENTION_CONFIG = RetentionConfig()
_SECONDS_PER_HOUR = 3600.0

# Bounds on the audit retention sweep cadence (tools.md section 7.4). The sweep
# runs at most hourly and at least every window, with a one-minute floor, so a
# short window (``30m``) is enforced near its edge while a long one (``14d``) does
# not spin. An expired row therefore lingers at most one interval, acceptable for a
# duration-based privacy control.
_AUDIT_SWEEP_MAX_INTERVAL_SECONDS = 3600.0
_AUDIT_SWEEP_MIN_INTERVAL_SECONDS = 60.0

# Upper bound on the post-turn capture extraction. The artifact rides before the
# stream's [DONE] sentinel (memory.md section 7), so a hung extraction would hold
# the completed turn open; this caps that wait, degrading a slow capture to no
# artifact rather than withholding [DONE]. Generous, since the reply already
# streamed and capture is a short, non-interactive completion.
_CAPTURE_TIMEOUT_SECONDS = 30.0

# Upper bound on titling a new chat after its first reply (#396). The title call
# runs before [DONE] (and before a buffered reply returns), so this is the most it
# can delay the end of a turn; past it the chat keeps its stand-in title. A title
# is a handful of tokens, so a few seconds is ample on a warm model.
_TITLE_TIMEOUT_SECONDS = 5.0


async def _retention_sweep_loop(interval_seconds: float) -> None:
    """Drive the memory retention sweep on a fixed cadence off the event loop.

    Runs ``sweep_retention`` (memory.md section 3: age expiry, tombstone purge,
    per-scope cap eviction) every ``interval_seconds`` so a running service does
    not let memory grow without bound or keep forgotten-by-policy facts recallable.
    The sweep is CPU/DB work, so it is offloaded to a worker thread rather than run
    inline on the loop. It reads the module-level ``memory_store`` each pass, so a
    store swapped in at runtime is honored. A sweep failure is logged and the loop
    continues; a cancel (shutdown) propagates out to stop the loop.

    A sweep that takes a memory out of recall (an age expiry or a cap eviction)
    forgets the turn-note memo while recall is on (:func:`forget_memory_notes`), so
    the memory stops riding the earlier messages of open chats (memory.md section 6).
    Purging tombstones alone changes nothing a note carries, since those memories
    already left recall when they were tombstoned.
    A sweep that raises forgets the memo too, since it may have committed an expiry
    or an eviction before it failed. A cancel that lands while a sweep is still in
    its worker thread forgets nothing: no report reached the loop.

    Arguments:
        interval_seconds: Seconds between sweeps.
    """
    while True:
        await asyncio.sleep(interval_seconds)
        # Skip the sweep while locked: the store engine is closed and its volume may
        # be unmounted, so touching it would only error, and on a persistent Linux
        # mount point a reconnect could recreate a fresh empty DB (issue #312).
        if panic.is_locked() or key_rotation.in_progress():
            continue
        # Only a report or a failure says what the sweep did. A cancel (shutdown)
        # that lands while the sweep is still in its worker thread forgets nothing.
        removed = False
        try:
            report = await store_call(memory_store.sweep_retention, time.time(), _RETENTION_CONFIG)
            removed = bool(report.soft_deleted or report.cap_evicted)
        except asyncio.CancelledError:
            raise
        except Exception:  # a sweep failure must not kill the periodic task
            removed = True  # it may have committed an expiry or an eviction first
            logger.warning("memory retention sweep failed, will retry next cycle", exc_info=True)
        if removed:
            forget_memory_notes()


def forget_memory_notes() -> None:
    """Forget the turn-note memo after a memory was edited or removed, if recall is on.

    A remembered note carries the memories recalled for its message, so a changed or
    removed memory must not keep riding it (memory.md section 6). With recall off no
    note carries a memory, so nothing is cleared and open chats keep their cached
    prefix. A new memory never needs this: it is in no remembered note.
    """
    if _memory_retriever is not None:
        forget_turn_notes()


def _log_eval_data() -> None:
    """Say once at startup which evaluation data the server read (#418).

    A missing comparison is a warning, not silence: without it there is no
    recommended model to fall back to beyond the built-in default, every model
    reads as not evaluated, and a local evaluation gets no verdict.
    """
    if packaged_comparison is not None:
        logger.info(
            "read the model comparison from %s; recommended model %s",
            _eval_data_dir,
            packaged_comparison.recommended,
        )
        return
    logger.warning(
        "no model comparison found in %s: every model reads as not evaluated and the "
        "recommended model falls back to %s; point SOTTO_EVAL_DATA_DIR at the directory "
        "holding comparison/%s/comparison.json",
        _eval_data_dir,
        recommended_tag(None),
        SUITE_VERSION,
    )


def _startup_pin_client() -> ModelManagementClient | None:
    """Return the client that pins the selected model at startup, if it can pin.

    Tests replace this so a lifespan run never reaches a real backend.

    Returns:
        The process model client when it has a ``pin`` method, else None.
    """
    return _model_client if hasattr(_model_client, "pin") else None  # type: ignore[return-value]


# The running (or finished) startup pin, kept so a test can wait for it.
_startup_pin_task: asyncio.Task[None] | None = None


def _start_startup_pin() -> asyncio.Task[None] | None:
    """Start loading the selected model resident in the background (#226, #418).

    A model that is already loaded answers the first turn at once, where a model
    loaded on demand makes that turn wait. But a cold load of a large model can take
    longer than the supervisor waits for ``/health``, so the pin runs beside the
    server rather than before it: the server answers at once, ``/health/ready``
    reports the model as loading, and a turn that arrives meanwhile is still served
    (Ollama loads the model on demand). The pin holds the model like a turn does, so
    a switch made while it runs does not unload the model until it ends. Once the
    model is loaded, and if it is still the model in use, the pin starts the prompt
    cache anchor on it (:func:`anchor_prompt_cache`, through
    :func:`orchestrator.models_rest.schedule_anchor`), which takes its own hold on the
    model before the pin lets go. Like a switch's pin, it is a live turn for the
    background work queue (:mod:`orchestrator.background_work`) until its lease ends,
    so no job sends the model a prompt while it loads or before the anchor runs.

    Returns:
        The pin task, or None when the model client cannot pin.
    """
    client = _startup_pin_client()
    if client is None:
        return None
    tag = selected_model()
    background_work.turn_started()
    lease = model_usage.acquire(tag, on_release=background_work.turn_finished)
    record_pin(tag, "loading")
    task = asyncio.create_task(_pin_selected_model_on_startup(client, tag, lease))
    # The pin releases the lease itself when it ends; this covers a task cancelled
    # before it ever ran, whose body (and so its finally) never executes.
    task.add_done_callback(lambda _task: lease.release())
    return task


async def _pin_selected_model_on_startup(
    client: ModelManagementClient, tag: str, lease: ModelLease
) -> None:
    """Load ``tag`` and keep it resident, bounded by ``_PIN_TIMEOUT_S``.

    The pin (Ollama ``keep_alive: -1``, residency verified) is applied to the resolved
    model whatever its source: an app pick, ``SOTTO_MODEL``, or the packaged
    recommendation. A model that will not load (not pulled, not resident afterwards,
    engine unreachable, or still loading when the bound runs out) is a warning naming
    the pull command and a failed state on ``/health/ready``, never a server failure.

    Arguments:
        client: The model-management client.
        tag: The model to pin.
        lease: The pin's hold on ``tag``, released when the pin ends however it ends.
    """
    try:
        # Checked and scheduled in one synchronous step: a switch that saved during the
        # pin is seen here (no anchor for a model no longer in use), and one that saves
        # later cancels this anchor, since both run in the same registry. The anchor
        # takes its own lease before this pin's is released.
        if await _pin_within_bound(client, tag) and selected_model() == tag:
            models_rest.schedule_anchor(tag, client, anchor_prompt_cache)
    finally:
        lease.release()


# Background work key of the residency check, and the monotonic time each model that is not
# the served one was first seen resident by this check (the hold-off tells "just loaded" from
# "left there").
RESIDENCY_KEY = "residency"
_foreign_first_seen: dict[str, float] = {}


def _agents_stopped() -> bool:
    """Whether the engine autobump tool has the agents stopped for an eval window.

    Returns:
        True when its state file says so, or cannot be read (stay out of its way).
    """
    try:
        return StateStore(default_state_dir(AUTOBUMP_STATE_DIR)).load().agents_stopped
    except (StateCorruptError, OSError):
        return True


async def _residency_loop(config: ResidencyConfig) -> None:
    """Queue the residency check every ``config.interval_s`` until cancelled.

    Arguments:
        config: The interval and hold-off.
    """
    while True:
        await asyncio.sleep(config.interval_s)
        background_work.submit(
            RESIDENCY_KEY, functools.partial(_run_residency_check, config), low_priority=True
        )


async def _run_residency_check(config: ResidencyConfig) -> None:
    """Load the served model again when something else evicted it, and anchor it.

    The startup pin checks residency once. Another client of the same Ollama can
    replace the model later (one runner), and then the owner's next voice turn pays
    the runner load plus a cold read of the whole prompt (27 s on the mini). This
    runs on the background work queue, so a live turn cancels it at any ``await``.
    It holds off while any other model was first seen resident by a check less than
    ``config.holdoff_s`` ago (someone just loaded it), never unloads anything itself, and
    does nothing while the store is locked or the autobump tool has the agents
    stopped. A reload logs one line. A model that is resident gets its anchored prompt
    sent again once it is ``config.keepwarm_s`` old (:func:`_keep_prompt_warm`).

    Arguments:
        config: The interval, hold-off and keep-warm period.
    """
    client = get_model_client()
    if not all(hasattr(client, name) for name in ("loaded_models", "pin", "digest_of")):
        return
    if _store_locked() or _agents_stopped():
        return
    tag = selected_model()
    lease = model_usage.acquire(tag)
    try:
        loaded = await client.loaded_models()  # type: ignore[attr-defined]
        if is_resident(tag, loaded) or is_resident(tag, loaded, await client.digest_of(tag)):  # type: ignore[attr-defined]
            _foreign_first_seen.clear()
            await _keep_prompt_warm(client, tag, config)
            return
        now = time.monotonic()
        names = {str(entry.get("name")) for entry in loaded}
        for gone in set(_foreign_first_seen) - names:
            del _foreign_first_seen[gone]
        for name in names:
            _foreign_first_seen.setdefault(name, now)
        if any(now - _foreign_first_seen[name] < config.holdoff_s for name in names):
            return
        started = time.monotonic()
        if await _pin_within_bound(client, tag) and selected_model() == tag:  # type: ignore[arg-type]
            await anchor_prompt_cache(client, tag, quiet=True)
            if _anchored_warm_key is not None:  # a failed anchor logged its own warning
                logger.info(
                    "the model %s was not resident; reloaded and anchored it in %.1f s",
                    tag,
                    time.monotonic() - started,
                )
    except ModelBackendError:
        logger.debug("the residency check could not reach the model backend", exc_info=True)
    finally:
        lease.release()


# The monotonic time the default prompt was last sent in full (:func:`_remember_anchored`), or
# None before any: the runner's prompt cache is as old as this, at best.
_warmed_at: float | None = None


async def _keep_prompt_warm(client: object, tag: str, config: ResidencyConfig) -> None:
    """Send the anchored prompt again when the runner may have dropped its snapshot.

    Ollama's MLX runner frees its whole prompt-cache trie while idle when the host is
    short of memory (measured: gone within 5 minutes on the mini, same runner), so the
    first turn after a quiet spell read all ~1,500 tokens cold (17 s). The anchor is
    cheap when the snapshot survived (one warm read, under a second; two on the
    two-request fallback) and restores it when it did not, in the background, where a live
    turn cancels it. It only repeats the
    prompt the last anchor sent: a changed tool block is the caps re-anchor's to send (a cold
    read of another block would evict the snapshot turns resume from).

    Arguments:
        client: The model client.
        tag: The served model, known resident.
        config: Supplies ``keepwarm_s``; 0 turns this off.
    """
    if config.keepwarm_s <= 0 or _last_anchor is None or _last_anchor[1] != tag:
        return
    # An anchor stamps ``_warmed_at`` when it ends, so at the next tick the prompt is the interval
    # minus the anchor's duration old. Half an interval of slack picks the nearest tick, so the wait
    # means what it says (60 s apart, not 120 s). A back-off of n intervals lands on tick n only
    # when the anchor takes at most half an interval (30 s); a longer one lands a tick or more
    # later.
    due_age = _keepwarm_wait(config) - config.interval_s / 2
    if _warmed_at is not None and time.monotonic() - _warmed_at < due_age:
        return
    key = _warm_key_for(await store_call(_anchor_context))
    if _anchored_warm_key is not None and key != _anchored_warm_key:
        return
    started = time.monotonic()
    await anchor_prompt_cache(client, tag, quiet=True)
    took = time.monotonic() - started
    logger.log(
        logging.INFO if took > _KEEPWARM_COLD_S else logging.DEBUG,
        "kept the prompt cache on %s warm in %.1f s%s",
        tag,
        took,
        " (it had been dropped)" if took > _KEEPWARM_COLD_S else "",
    )
    _note_keepwarm_result(config, dropped=took > _KEEPWARM_COLD_S)


# Keep-warm anchors in a row that found the cache dropped. Each one read the whole prompt cold
# (20 s or more) with the runner serial, so a host that cannot hold the cache would otherwise spend
# a third of its time re-reading it while a live turn waits. The wait before the next one doubles
# per drop, up to :data:`_KEEPWARM_MAX_FACTOR` times ``keepwarm_s``, and a warm answer clears it.
_keepwarm_drops = 0
_keepwarm_tag: str | None = None
_KEEPWARM_MAX_FACTOR = 8


def _keepwarm_wait(config: ResidencyConfig) -> float:
    """The age the anchored prompt must reach before keep-warm sends it again."""
    return config.keepwarm_s * min(2**_keepwarm_drops, _KEEPWARM_MAX_FACTOR)


def _note_keepwarm_result(config: ResidencyConfig, *, dropped: bool) -> None:
    """Record whether a keep-warm anchor found the cache dropped, and log a changed back-off.

    A failed anchor (``_anchored_warm_key`` cleared and not set again) says nothing about the
    runner's cache, so it leaves the count alone.

    Arguments:
        config: Supplies ``keepwarm_s``.
        dropped: True when the anchor read the prompt cold.
    """
    global _keepwarm_drops
    if _anchored_warm_key is None:
        return
    if dropped:
        _keepwarm_drops += 1
        logger.info(
            "keep-warm backing off: the prompt cache was dropped %d time%s in a row, "
            "next check in %.0f s",
            _keepwarm_drops,
            "" if _keepwarm_drops == 1 else "s",
            _keepwarm_wait(config),
        )
    elif _keepwarm_drops:
        _keepwarm_drops = 0
        logger.info("keep-warm back-off cleared: the prompt cache held")


# A keep-warm anchor slower than this read the prompt cold: the snapshot had been dropped.
_KEEPWARM_COLD_S = 5.0

# One cold read of the ~1,600-token prompt takes about 20 s on the mini, two (the
# two-request fallback) about 40 s. The bound leaves headroom while making sure a hung backend
# cannot hold the model's lease (and so defer a switch's unload of it) for long.
_ANCHOR_TIMEOUT_S = 120.0

# The client and tag the last anchor ran on, so a change in the sole phone's gated tools
# can anchor again (:func:`_reanchor_for_caps`), or None before any anchor.
_last_anchor: tuple[object, str] | None = None

# An anchor that could not read the store because it was locked: the client and tag
# to anchor again after the next successful unlock, or None.
_anchor_after_unlock: tuple[object, str] | None = None


# Whether the store cannot be read right now: a panic lock, or store encryption on
# with no key held yet (before the phone delivers it). One predicate with the
# background work queue's, kept under this name so a test can patch it here.
_store_locked = store_locked


# Seconds the sole phone's gated tool set must stay unchanged before the anchor runs
# again, so a phone on a flapping link costs one anchor per settled state, not two
# model requests per cycle.
_CAPS_SETTLE_S = 5.0


def _call_later(delay: float, callback: Callable[[], None]) -> asyncio.TimerHandle:
    """Run ``callback`` on the event loop after ``delay`` seconds (a test swaps this)."""
    return asyncio.get_running_loop().call_later(delay, callback)


# The pending settle timer of :func:`_reanchor_for_caps`, or None.
_caps_reanchor_timer: asyncio.TimerHandle | None = None


def _reanchor_for_caps() -> None:
    """Note that the sole phone's gated tools changed; anchor again once that settles.

    The control channel calls this from its report path, so it awaits nothing: it
    only (re)starts a :data:`_CAPS_SETTLE_S` timer, and each newer change cancels the
    one before it. :func:`_run_caps_reanchor` does the work when the timer fires.
    """
    global _caps_reanchor_timer
    if _caps_reanchor_timer is not None:
        _caps_reanchor_timer.cancel()
    _caps_reanchor_timer = _call_later(_CAPS_SETTLE_S, _run_caps_reanchor)


def cancel_caps_reanchor() -> None:
    """Drop a pending settled re-anchor (shutdown)."""
    global _caps_reanchor_timer
    if _caps_reanchor_timer is not None:
        _caps_reanchor_timer.cancel()
        _caps_reanchor_timer = None


def _run_caps_reanchor() -> None:
    """Anchor the prompt cache again, now that the sole phone's gated tools settled.

    The tool block is part of the prompt, so a change in what the sole phone gates
    leaves the last anchor on a block no real turn renders. This schedules a fresh
    anchor on the model in use, the way a switch does. It does nothing before the
    first anchor (that one reads the current reports) or after a model switch away
    from the anchored tag. While the store is locked it owes the anchor to the next
    unlock (:func:`_anchor_once_unlocked`) instead of dropping it.
    """
    global _caps_reanchor_timer, _anchor_after_unlock
    _caps_reanchor_timer = None
    if _last_anchor is None:
        return
    client, tag = _last_anchor
    if selected_model() != tag:
        return
    if _store_locked():
        _anchor_after_unlock = (client, tag)
        return
    # A queued job, not a scheduled anchor: a live turn cancels it at once and it
    # reruns after the turn, so a phone reconnecting never makes its owner's first
    # turn wait behind cache warming.
    background_work.submit(CAPS_REANCHOR_KEY, _run_caps_warm)


# Background work key of the re-anchor after the sole phone's gated tools settle.
CAPS_REANCHOR_KEY = "caps-reanchor"

# The warm key (:func:`warm_key`) of the default project's prompt as last sent in full,
# by the startup anchor or the settled re-anchor; None before any, or after a switch
# or an unlock puts it in doubt. A flap that ends where it began renders this prompt
# again, which the runner still holds, so the re-anchor sends nothing.
_anchored_warm_key: str | None = None


async def _run_caps_warm() -> None:
    """Anchor the default project's prompt again, unless it was the last one anchored.

    Runs on the background work queue, so a live turn cancels it at any ``await`` and
    it runs again once the model is free (agent-loop.md 7.5). The key is only recorded
    after the anchor finishes, so a cancelled run is sent again.
    """
    client = get_model_client()
    if not hasattr(client, "stream"):
        return
    if _caps_report(None) is None:
        # No phone reported (it dropped, or reconnected and has not yet): a prompt
        # rendered without one is no phone's, and a cold read of it evicts the
        # snapshot the phone's next turn resumes from.
        return
    ctx = await store_call(_anchor_context)
    tag = selected_model()
    key = _warm_key_for(ctx)
    if key == _anchored_warm_key:
        return
    lease = model_usage.acquire(tag)
    try:
        finished = await anchor_chat_prompt(client, tag, ctx)  # type: ignore[arg-type]
    finally:
        lease.release()
    if finished:
        _remember_anchored(key, tag)


def _remember_anchored(key: str, tag: str) -> None:
    """Record ``key`` as the anchored prompt, if ``tag`` is still the model in use."""
    global _anchored_warm_key, _warmed_at, _keepwarm_tag, _keepwarm_drops
    if selected_model() == tag:
        _anchored_warm_key = key
        _warmed_at = time.monotonic()
        if tag != _keepwarm_tag:
            # A switch starts a fresh cache history; an earlier model's drops say nothing about it.
            _keepwarm_tag, _keepwarm_drops = tag, 0


def _anchor_once_unlocked() -> None:
    """Run the anchor a locked store put off, now that ``POST /v1/unlock`` succeeded.

    Only the model still in use is anchored, and only once.
    """
    global _anchor_after_unlock
    pending, _anchor_after_unlock = _anchor_after_unlock, None
    if pending is None:
        return
    client, tag = pending
    if selected_model() == tag:
        models_rest.schedule_anchor(tag, client, anchor_prompt_cache)  # type: ignore[arg-type]


def _anchor_context() -> TurnContext:
    """Build the context a new turn in the default project would have, minus history.

    The anchor's system message must be a real turn's byte for byte, so this resolves
    the project and tools the way a turn that names no project and a new chat does.

    Returns:
        A turn context with the default project's instructions and tool exposure and
        the current time; its history is empty.
    """
    # A chat in the default project is in no project, so it never carries notes
    # (session_notes_block), and neither does the anchor.
    return warm_context(default_project(), None)


def warm_context(project: Project, chat_id: str | None) -> TurnContext:
    """Build the context the next turn of a chat would have, minus history.

    The project, tools and notes block resolve the way :func:`_run_routed_turn`
    resolves them, so the system message a warm sends is that turn's byte for byte.
    The notes block is read without freezing anything
    (:func:`session_notes_block` with ``record=False``): the chat's frozen block
    while its session is open, else the project's current notes. Warming a chat
    never starts its session.

    Arguments:
        project: The project the turn runs in.
        chat_id: The chat, or None for a new chat in ``project``.

    Returns:
        A turn context with the project's instructions, notes and tool exposure and
        the current time; its history is empty.
    """
    ctx = TurnContext(
        chat_id=chat_id,
        project_id=project.id,
        history=[],
        enabled_tools=[],
        disabled_tools=[],
        project_instructions=project.instructions,
        now=current_turn_now(),
    )
    apply_turn_tools(
        ctx,
        store,
        project_id=project.id,
        chat_id=chat_id,
        peer_id=None,
        web_search_configured=load_tools_config().searxng_url is not None,
        dispatch_enabled=_tool_dispatcher is not None,
        caps_lookup=_caps_report,
    )
    ctx.project_notes = session_notes_block(project.id, chat_id, record=False)
    return ctx


async def anchor_prompt_cache(client: object, tag: str, *, quiet: bool = False) -> None:
    """Anchor the model runner's prompt cache for ``tag`` (agent-loop.md section 7.3).

    Run in the background, through :func:`orchestrator.models_rest.schedule_anchor`,
    after the model is pinned at startup or by a switch, holding the model's lease. It
    is best-effort and never fails startup or a switch:

    - a client that cannot stream is skipped;
    - a model that is no longer the one in use when the anchor starts is skipped;
    - a locked store (a panic lock, or encryption on with no key yet) cannot be read
      for the default project, so the anchor is put off until ``POST /v1/unlock``;
    - the whole anchor is bounded by ``_ANCHOR_TIMEOUT_S``, and a timeout or any other
      failure is a warning.

    The time it took is logged at info.

    Arguments:
        client: The model client that pinned ``tag``; skipped unless it can stream.
        tag: The model to anchor.
        quiet: Log the finish at debug (a caller that logs its own line).
    """
    global _anchor_after_unlock, _last_anchor, _anchored_warm_key
    if not hasattr(client, "stream"):
        return
    _last_anchor = (client, tag)
    _anchored_warm_key = None
    if selected_model() != tag:
        logger.info("skipped the prompt-cache anchor on %s: it is no longer the model in use", tag)
        return
    if _store_locked():
        _anchor_after_unlock = (client, tag)
        logger.info("the store is locked; the prompt cache on %s is anchored after unlock", tag)
        return
    started = time.monotonic()
    try:
        async with asyncio.timeout(_ANCHOR_TIMEOUT_S):
            await send_prompt_anchor(
                client,  # type: ignore[arg-type]
                tag,
                _anchor_context(),
                assembler=_DEFAULT_ASSEMBLER,
            )
    except TimeoutError:
        logger.warning(
            "the prompt-cache anchor on %s did not finish within %g s; gave it up",
            tag,
            _ANCHOR_TIMEOUT_S,
        )
        return
    except Exception:
        if _store_locked():
            _anchor_after_unlock = (client, tag)
        logger.warning(
            "could not anchor the prompt cache on %s; the next turn may read its whole prompt cold",
            tag,
            exc_info=True,
        )
        return
    _remember_anchored(_warm_key_for(_anchor_context()), tag)
    logger.log(
        logging.DEBUG if quiet else logging.INFO,
        "anchored the prompt cache on %s in %.1f s (its first read is cold by design)",
        tag,
        time.monotonic() - started,
    )


async def anchor_chat_prompt(client: ModelClient, tag: str, ctx: TurnContext) -> bool:
    """Anchor the prompt cache for one chat's context (agent-loop.md section 7.5).

    The same anchor the startup pin and a switch send
    (:func:`orchestrator.prompt_anchor.anchor_prompt_cache`), for the system message
    of ``ctx`` rather than the default project's, bounded by ``_ANCHOR_TIMEOUT_S``
    like theirs. A timeout is a warning; any other failure is raised to the
    background work queue, which logs it.

    Arguments:
        client: The model client to send the anchor through.
        tag: The model to anchor, the one in use.
        ctx: The chat's turn context, from :func:`warm_context`.

    Returns:
        True when the anchor finished, False when it timed out.
    """
    started = time.monotonic()
    try:
        async with asyncio.timeout(_ANCHOR_TIMEOUT_S):
            await send_prompt_anchor(client, tag, ctx, assembler=_DEFAULT_ASSEMBLER)
    except TimeoutError:
        logger.warning(
            "the prompt warm on %s did not finish within %g s; gave it up",
            tag,
            _ANCHOR_TIMEOUT_S,
        )
        return False
    logger.info("warmed a project prompt on %s in %.1f s", tag, time.monotonic() - started)
    return True


def submit_chat_warm(chat_id: str) -> str | None:
    """Queue a warm of the prompt a chat's next turn will use, when the owner opens it.

    Nothing is queued for a chat that is gone, a chat in no project (its turns are
    refused, api.md 7.3), or while the store is locked. A queued warm records the chat
    as the one used last (:func:`_remember_recent_chat`), so the re-anchor after
    background work (:func:`_run_reanchor`) warms it again while it is recent.

    Arguments:
        chat_id: The chat being opened.

    Returns:
        The queued job's key, or None when nothing was queued.
    """
    if _store_locked():
        return None
    chat = store.get_chat(chat_id)
    if chat is None or chat.project_id is None:
        return None
    project = store.get_project(chat.project_id)
    if project is None:
        return None
    key = _submit_warm(project, chat_id)
    _remember_recent_chat(chat_id)
    return key


def submit_project_warm(project_id: str) -> str | None:
    """Queue a warm of the prompt a new chat in a project will use, after its notes change.

    A chat with an open notes session keeps its frozen block, so this warms the
    project's current block: the one a new chat, or a chat starting a new session,
    will carry. The job is keyed by the project (``warm-project:<id>``), not by the
    prompt, so a burst of note changes collapses into one waiting job, which renders
    the block as it is when it runs. The default project has no notes, so nothing is
    queued for it, nor for a project that is gone, nor while the store is locked.

    Arguments:
        project_id: The project whose notes changed.

    Returns:
        The queued job's key, or None when nothing was queued.
    """
    if _store_locked() or project_id == default_project_id():
        return None
    if store.get_project(project_id) is None:
        return None
    key = f"warm-project:{project_id}"
    background_work.submit(key, _ChatWarm(project_id, None))
    return key


# Remembers which quiet shared chats it queued, so a scan does not queue one twice.
_extraction_scheduler = ExtractionScheduler()

# The key of the job that re-anchors the prompts the owner is likely to use next,
# queued at low priority after a background job that called the model.
REANCHOR_KEY = "reanchor"

# The chat the owner used last and when, on :func:`_wall_clock`: opened through
# ``POST /v1/chats/{id}/warm`` or given a stored turn (text or voice). The re-anchor
# warms its prompt again while it is recent.
_recent_chat: tuple[str, float] | None = None


def _remember_recent_chat(chat_id: str) -> None:
    """Record ``chat_id`` as the chat the owner used last, for the re-anchor.

    Arguments:
        chat_id: The chat just opened or just given a stored turn.
    """
    global _recent_chat
    _recent_chat = (chat_id, _wall_clock())


async def requeue_warms_for_switch() -> list[str]:
    """Queue the waiting chat warms again under the new model's keys, after a switch.

    A chat warm is keyed by the prompt rendered for the model in use when it was
    queued (``warm:``, :func:`warm_key`), and it runs on the model in use when it runs.
    After a switch the new model has none of those prompts cached, so each waiting
    warm (a warm the switch preempted included) is taken off the queue and queued
    again under the key of the prompt it now sends, keeping its priority, so it still
    dedupes with any warm queued later for the same prompt. A warm of the default
    project's new-chat prompt is not queued again, since the switch anchors that
    prompt itself (agent-loop.md 7.3), nor is one whose chat or project is gone. The
    re-anchor and project warms carry no model in their keys (they render when they
    run), so they stay where they are.

    Takes the warms off the queue in one step on the event loop, then reads the store
    on a worker thread (:func:`store_call`).

    Returns:
        The keys queued again.
    """
    taken = background_work.take_pending(lambda key: key.startswith("warm:"))
    warms = [(job, low) for _key, job, low in taken if isinstance(job, _ChatWarm)]
    if not warms:
        return []
    return await store_call(_requeue_warms, warms)


def _requeue_warms(warms: list[tuple[_ChatWarm, bool]]) -> list[str]:
    """Queue chat warms again under the keys of the model in use. Runs on a worker thread.

    Arguments:
        warms: Each warm taken off the queue, with whether it was low priority.

    Returns:
        The keys queued, each once.
    """
    if _store_locked():
        return []
    anchored = _warm_key_for(_anchor_context())
    queued: dict[str, None] = {}
    for warm, low_priority in warms:
        ctx = _warm_target(warm.project_id, warm.chat_id)
        if ctx is None:
            continue
        key = _warm_key_for(ctx)
        if key == anchored:
            continue
        background_work.submit(key, warm, low_priority=low_priority)
        queued[key] = None
    return list(queued)


class _CallCountingClient:
    """Wraps a model client to count the requests a background job sends.

    Arguments:
        client: The model client to forward to.
    """

    def __init__(self, client: ModelClient) -> None:
        self._client = client
        self.calls = 0

    def stream(self, request: ModelRequest) -> AsyncIterator[ModelEvent]:
        """Count the request and stream it through the wrapped client.

        Arguments:
            request: The model request.

        Returns:
            The wrapped client's event stream.
        """
        self.calls += 1
        return self._client.stream(request)


def _poll_extraction() -> None:
    """Queue an extraction for each shared chat that has gone quiet (memory.md 11).

    One scan of :func:`orchestrator.note_extraction.extraction_loop`, run on a worker
    thread since it reads the store. Each chat is queued on the background model work
    queue under ``extract:<chat id>``, so a second request for the same chat replaces
    the waiting one.
    """
    _extraction_scheduler.poll(
        store,
        now=_wall_clock(),
        default_project_id=default_project_id(),
        submit=_submit_extraction,
    )


def _submit_extraction(chat_id: str) -> None:
    """Queue the extraction of one chat's new messages on the background queue.

    Arguments:
        chat_id: The chat to read.
    """
    background_work.submit(f"extract:{chat_id}", functools.partial(_run_extraction, chat_id))


async def _run_extraction(chat_id: str) -> None:
    """Run one queued extraction: write notes from a shared chat's new messages.

    Runs on the background work queue, so a live turn cancels it at any ``await`` and
    it runs again later, reading from the same watermark. It reads the model in use
    and takes that model's lease in one step when it runs, never at submit, and holds
    it for every model call of the job (the extraction and any cap merge). A change
    to the project's notes queues a warm of its prompt (:func:`submit_project_warm`).

    A job that sent the model any prompt (the extraction, a cap merge) may have
    evicted the cache snapshot of the prompt the owner uses next, so however it ends
    (notes changed or not, failed, or cut off by a live turn) it then queues the
    low-priority re-anchor (:func:`_run_reanchor`, agent-loop.md section 7.5).

    Arguments:
        chat_id: The chat to read.
    """
    client = get_model_client()
    if not hasattr(client, "stream"):
        return
    default_id = await store_call(default_project_id)
    counted = _CallCountingClient(client)
    # Read and held in one step, with no await between, so a switch saved meanwhile
    # either is seen here or defers its unload until this lease ends.
    tag = selected_model()
    lease = model_usage.acquire(tag)
    try:
        await extract_chat(
            chat_id,
            store=store,
            client=counted,
            model=tag,
            default_project_id=default_id,
            on_notes_changed=submit_project_warm,
            clock=_wall_clock,
        )
    finally:
        lease.release()
        if counted.calls:
            # Synchronous and cheap, so it is queued even while a cancel unwinds.
            background_work.submit(REANCHOR_KEY, _run_reanchor, low_priority=True)


async def _run_reanchor() -> None:
    """Queue warms of the prompts the owner is likely to use next (agent-loop.md 7.5).

    Queued at low priority after a background job that called the model, since that
    job's prompt may have evicted their cache snapshots. It sends nothing itself: it
    queues, at low priority, a warm of the default project's prompt (the one every
    voice command uses) and of the chat the owner used last (opened, or given a
    stored text or voice turn; :func:`_remember_recent_chat`), when that was within
    :data:`~orchestrator.chat_organization.NOTES_SESSION_GAP_S`. Each warm is keyed
    by its prompt (:func:`warm_key`), so it dedupes with a warm already waiting for
    the same prompt, and like every job it yields to a live turn. Nothing is queued
    while the store is locked.
    """
    if _store_locked():
        return
    await store_call(_submit_reanchor_warms)


def _submit_reanchor_warms() -> None:
    """Queue the re-anchor's warms. Synchronous store reads, so run on a worker thread."""
    if _store_locked():
        return
    default_id = default_project_id()
    default = store.get_project(default_id) if default_id is not None else None
    if default is not None:
        _submit_warm(default, None, low_priority=True)
    recent = _recent_chat
    if recent is None:
        return
    chat_id, used_at = recent
    if _wall_clock() - used_at > NOTES_SESSION_GAP_S:
        return
    chat = store.get_chat(chat_id)
    if chat is None or chat.project_id is None:
        return
    project = store.get_project(chat.project_id)
    if project is not None:
        _submit_warm(project, chat_id, low_priority=True)


def _submit_warm(project: Project, chat_id: str | None, *, low_priority: bool = False) -> str:
    """Queue a chat's warm keyed by the prompt it would send now (:func:`warm_key`).

    The key is computed from the model in use and the store as they are now, so two
    chats with one prompt share one warm. The job itself reads both again when it
    runs (:func:`_run_warm`), since either may change while it waits.

    Arguments:
        project: The project the chat is in.
        chat_id: The chat to warm, or None for a new chat in ``project``.
        low_priority: Whether the warm waits until no normal job is waiting.

    Returns:
        The queued job's key.
    """
    key = _warm_key_for(warm_context(project, chat_id))
    background_work.submit(key, _ChatWarm(project.id, chat_id), low_priority=low_priority)
    return key


def _warm_key_for(ctx: TurnContext) -> str:
    """Return the warm key of the system message ``ctx`` renders for the model in use.

    Arguments:
        ctx: A turn context from :func:`warm_context`.

    Returns:
        The background work key, ``warm:<hex digest>`` (:func:`warm_key`).
    """
    return warm_key(*_DEFAULT_ASSEMBLER.build_system(ctx, model=selected_model()))


@dataclass(frozen=True, slots=True)
class _ChatWarm:
    """One queued warm of a chat's prompt, as a background job.

    It names its target rather than its prompt, so a model switch can queue it again
    under the key of the prompt it will send on the new model
    (:func:`requeue_warms_for_switch`).

    Arguments:
        project_id: The project the warm was queued for.
        chat_id: The chat to warm, or None for a new chat in the project.
    """

    project_id: str
    chat_id: str | None

    async def __call__(self) -> None:
        """Run the warm (:func:`_run_warm`)."""
        await _run_warm(self.project_id, self.chat_id)


def _warm_target(project_id: str, chat_id: str | None) -> TurnContext | None:
    """Read the context a queued warm sends now, or None when there is nothing to warm.

    A chat moved since the warm was queued warms its new project; a chat or project
    deleted meanwhile warms nothing. Synchronous store reads, so a job runs this on
    a worker thread, off the loop that serves live turns.

    Arguments:
        project_id: The project the warm was queued for.
        chat_id: The chat to warm, or None for a new chat in the project.

    Returns:
        The turn context to warm, or None.
    """
    if chat_id is not None:
        chat = store.get_chat(chat_id)
        if chat is None or chat.project_id is None:
            return None
        project_id = chat.project_id
    project = store.get_project(project_id)
    if project is None:
        return None
    return warm_context(project, chat_id)


async def _run_warm(project_id: str, chat_id: str | None) -> None:
    """Run one queued warm: anchor the prompt the chat's next turn would send now.

    Runs on the background work queue, so a live turn cancels it at any ``await``
    and it runs again later. It rebuilds the context from the store when it runs
    (:func:`_warm_target`, on a worker thread), then reads the model in use and
    takes that model's lease in one step, never at submit.

    Arguments:
        project_id: The project the warm was queued for.
        chat_id: The chat to warm, or None for a new chat in the project.
    """
    client = get_model_client()
    if not hasattr(client, "stream"):
        return
    ctx = await store_call(_warm_target, project_id, chat_id)
    if ctx is None:
        return
    # Read and held in one step, with no await between, so a switch saved meanwhile
    # either is seen here or defers its unload until this lease ends.
    tag = selected_model()
    lease = model_usage.acquire(tag)
    try:
        await anchor_chat_prompt(client, tag, ctx)
    finally:
        lease.release()


async def _pin_within_bound(client: ModelManagementClient, tag: str) -> bool:
    """Pin ``tag`` within ``_PIN_TIMEOUT_S`` and record how it went.

    Arguments:
        client: The model-management client.
        tag: The model to pin.

    Returns:
        True when the model loaded, False when the pin failed (already logged).
    """
    try:
        async with asyncio.timeout(models_rest._PIN_TIMEOUT_S):
            await client.pin(tag)
    except TimeoutError as error:
        logger.warning(
            "could not load the selected model '%s' at startup: it did not finish "
            "loading within %g s",
            tag,
            models_rest._PIN_TIMEOUT_S,
        )
        finish_pin(tag, "failed", pin_failure_code(error))
    except Exception as error:
        # The full reason stays in the server log; /health/ready is peer-exempt, so it
        # reports only the fixed failure code.
        logger.warning(
            "could not load the selected model '%s' at startup: %s; "
            "turns will fail until it is pulled (ollama pull %s)",
            tag,
            error,
            tag,
        )
        finish_pin(tag, "failed", pin_failure_code(error))
    else:
        finish_pin(tag, "loaded")
        return True
    return False


def _audit_sweep_interval(window_seconds: float) -> float:
    """Resolve the audit sweep cadence for a retention window (tools.md 7.4).

    Clamped so the sweep runs at most hourly and at least every window, with a
    one-minute floor: a short window is enforced near its edge without a long one
    causing a busy loop.

    Arguments:
        window_seconds: The retention window in seconds.

    Returns:
        The seconds to wait between sweeps.
    """
    return max(
        _AUDIT_SWEEP_MIN_INTERVAL_SECONDS,
        min(window_seconds, _AUDIT_SWEEP_MAX_INTERVAL_SECONDS),
    )


async def _audit_sweep_loop(interval_seconds: float, window_seconds: float) -> None:
    """Enforce the audit retention window on a fixed cadence (tools.md 7.4).

    Mirrors :func:`_retention_sweep_loop`: a periodic, thread-offloaded,
    failure-tolerant loop that prunes every audit record older than the window so
    an unattended box does not accumulate expired rows. It reads the module-level
    ``_audit_log`` each pass, so a log swapped in at runtime is honored, and a prune
    failure is logged and the loop continues; a cancel (shutdown) propagates out.
    The loop is started only when retention is a finite window, so ``off`` and
    ``indefinite`` never sweep.

    Arguments:
        interval_seconds: Seconds between sweeps.
        window_seconds: The retention window; records older than it are pruned.
    """
    while True:
        await asyncio.sleep(interval_seconds)
        # Skip while locked, for the same reason as the memory sweep: the engine is
        # closed and its volume may be gone (issue #312).
        if panic.is_locked() or key_rotation.in_progress():
            continue
        log = _audit_log
        if log is None:
            continue
        try:
            await store_call(log.prune, time.time() - window_seconds)
        except asyncio.CancelledError:
            raise
        except Exception:  # a prune failure must not kill the periodic task
            logger.warning("audit retention sweep failed, will retry next cycle", exc_info=True)


def _open_stores() -> None:
    """Build every process-wide durable store that is still a lazy holder.

    Importing this module opens nothing; this is the one place startup does. A store a
    test swapped for a ready object is not a holder and is left alone.
    """
    for handle in (store, _memory_stack, sync_store, _audit_log):
        if isinstance(handle, Lazy):
            handle.resolve()
    key_rotation.warn_if_copy_pending(store)
    if crypto.encryption_enabled() and key_rotation.held_key_is_stale(store):
        # A SOTTO_STORE_KEY from before a rotation: do not seal writes under it. The
        # phone's delivery or an unlock brings the right key.
        crypto.lock()
        logger.warning(
            "SOTTO_STORE_KEY does not open this store's canary; not holding it, "
            "the store stays locked until the right key arrives"
        )


@contextlib.asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    """Pin the selected model and run the background sweepers (memory.md 3, tools.md 7.4).

    On startup a removed model setting that is still in the environment is named in
    a warning, the evaluation data read is named, and the selected model starts
    loading resident in the background (#226, #418), so the server answers before a
    cold load finishes, and then anchors the prompt cache on it (agent-loop.md section
    7.3); shutdown cancels a pin or anchor still running, including one a model switch
    started. Without this hook the
    memory retention model never runs in the service either: the store grows
    without bound, tombstones never hard-purge, and the per-scope cap is never
    enforced. When a finite audit retention window is configured, a
    second sweeper enforces it so expired audit rows do not accumulate. Both
    sweepers are started for the process lifetime and cancelled cleanly on shutdown.
    So is the background model work queue (:mod:`orchestrator.background_work`),
    which runs note extraction and pre-warms only while no live turn uses the model;
    shutdown cancels the job it is running and drops the ones waiting. The note
    extraction scan (:func:`orchestrator.note_extraction.extraction_loop`) runs
    beside the sweepers: every minute it queues an extraction for each shared chat
    that has gone quiet, and it skips while the store is locked.

    When a sidecar socket is configured, the sync acceptor starts too (sync.md 14):
    in the background it learns the Mac's device id, brings ``tool_policy`` in step
    with the change log, and then serves every phone ``sotto/sync/1`` stream.
    Shutdown closes its sessions and its pending attach, then waits for any write
    the sync hub still has in flight. With tool dispatch on as well, the phone
    control channel starts its attach loop beside it, so a phone's control stream
    (and its opening ``caps.report``) is taken as soon as the phone connects;
    shutdown cancels the pending attach and closes every control stream first.

    Audit debug mode is an active, announced state, not a silent flag (tools.md
    7.4): when it is actually recording argument content, a warning is logged at
    startup so the owner sees that the trail is knowingly keeping PII.

    Arguments:
        _app: The FastAPI application (unused; the sweepers read the module state).
    """
    # Open and migrate the durable stores now, so a bad store configuration (or a
    # SOTTO_STORE_REQUIRE_EXISTING refusal) fails startup instead of the first request.
    await run_in_threadpool(_open_stores)
    await store_call(_restore_caps)
    warn_removed_model_env_vars()
    _log_eval_data()
    global _startup_pin_task
    pin = _startup_pin_task = _start_startup_pin()
    residency = load_residency_config()
    if _recording_argument_content():
        logger.warning(
            "audit debug mode is ON: the audit trail is recording tool argument "
            "content (potential PII). Unset SOTTO_AUDIT_DEBUG to record metadata only."
        )
    interval = _RETENTION_CONFIG.sweep_interval_hours * _SECONDS_PER_HOUR
    sweepers = [
        asyncio.create_task(_retention_sweep_loop(interval)),
        asyncio.create_task(extraction_loop(_poll_extraction), name="note extraction"),
    ]
    if residency.interval_s > 0:
        sweepers.append(asyncio.create_task(_residency_loop(residency), name="model residency"))
    background_work.start()
    if _audit_config.retention.sweeps and _audit_config.retention.window_seconds is not None:
        window = _audit_config.retention.window_seconds
        sweepers.append(
            asyncio.create_task(_audit_sweep_loop(_audit_sweep_interval(window), window))
        )
    acceptor = sync_acceptor
    if acceptor is not None:
        await acceptor.start()
    control = _control_channel()
    if control is not None:
        await control.start()
    try:
        yield
    finally:
        # Every step runs even when an earlier one raised: a failure is logged with
        # its traceback and shutdown goes on, so one closer cannot strand the rest.
        if control is not None:
            await _shutdown_step("the phone control channel", control.aclose())
        if acceptor is not None:
            await _shutdown_step("the sync acceptor", acceptor.aclose())
        await _shutdown_step("the sync hub", sync_hub.aclose())
        await _shutdown_step("the background model work", background_work.aclose())
        background = [*sweepers, pin] if pin is not None else sweepers
        for task in background:
            task.cancel()
        for task in background:
            await _shutdown_step(f"the background task {task.get_name()}", _reap(task))
        cancel_caps_reanchor()
        await _shutdown_step("the pending prompt anchors", cancel_pending_anchors())
        await _shutdown_step("the pending model releases", cancel_pending_releases())


async def _reap(task: asyncio.Task[None]) -> None:
    """Wait for a cancelled background task, treating its cancellation as success."""
    with contextlib.suppress(asyncio.CancelledError):
        await task


async def _shutdown_step(what: str, step: Awaitable[None]) -> None:
    """Run one shutdown step, logging (not raising) any failure.

    Arguments:
        what: Names the step in the log line.
        step: The awaitable that performs it.
    """
    try:
        await step
    except Exception:
        logger.exception("shutdown: closing %s failed; continuing", what)


app = FastAPI(
    title="sotto Orchestrator",
    version=__version__,
    summary="OpenAI-compatible orchestration surface for sotto.",
    lifespan=lifespan,
)

# Every error this app returns uses the OpenAI envelope, not FastAPI's default
# {"detail": ...} shape (api.md section 9). The handlers re-wrap APIError, request
# validation failures, and any other HTTPException into that single envelope.
install_error_handlers(app)


# The lock/unlock control plane is owned by the local mac-app supervisor (or an OS
# panic script), which reaches the orchestrator on loopback with no iroh peer
# identity, so it is exempt from the peer-header backstop. This is a deliberate
# local-trust boundary: the Mac binds loopback only and exposes no public surface
# (run(): never 0.0.0.0), so only a process already on the box can reach these. A
# local caller triggering a lock is an accepted availability tradeoff (a defensive
# stop, and any local process could disrupt the service by other means anyway);
# under encryption an unlock still requires the session key in the body, so it is
# key-gated, not merely peer-exempt (issue #312).
_LOCK_CONTROL_PATHS = frozenset({"/v1/lock", "/v1/unlock"})

# Liveness and readiness probes are local infrastructure checks (the container
# healthcheck and the compose bring-up hit them without a peer header), not peer
# traffic, so they are exempt from the backstop below. This preserves the module
# contract that /health never returns 401/403. The lock control plane is exempt for
# the reason above.
_PEER_EXEMPT_PATHS = frozenset({"/health", "/health/ready"}) | _LOCK_CONTROL_PATHS

# Paths that stay reachable while the orchestrator is locked: the health probes
# (which report the locked state) and the lock control plane itself (so a panic can
# be lifted). Every other path is refused with a 503 while locked (issue #312).
_LOCK_EXEMPT_PATHS = frozenset({"/health", "/health/ready"}) | _LOCK_CONTROL_PATHS


@app.middleware("http")
async def enforce_peer_header(request: Request, call_next):  # type: ignore[no-untyped-def]
    """Reject any inbound request that did not arrive through the sidecar.

    The liveness and readiness probes (``/health``, ``/health/ready``) are exempt so
    the container healthcheck and compose bring-up work without a peer header.

    The Mac sidecar stamps ``X-Sotto-Peer`` (the dialing peer's iroh EndpointId) on
    every request it forwards, so a request reaching this loopback surface without it
    did not come through the sidecar. The orchestrator rejects it as defense in depth
    (audio.md sections 2.1 and 9): only the sidecar should reach ``127.0.0.1:8000``,
    so a local process or user must not be able to bypass the iroh trust boundary and
    hit the full API. This is not app-layer authorization (the peer identity is still
    enforced at the sidecar); it is a fail-closed backstop, disabled only by the
    documented ``SOTTO_ALLOW_MISSING_PEER`` escape hatch for a direct, sidecar-less
    local run (audio.md section 2.1).

    Arguments:
        request: The inbound request.
        call_next: The downstream ASGI handler.

    Returns:
        The downstream response, or a 403 envelope when the header is required and
        absent.
    """
    if (
        request.url.path not in _PEER_EXEMPT_PATHS
        and require_peer_header()
        and not request.headers.get(PEER_HEADER, "").strip()
    ):
        return JSONResponse(
            status_code=403,
            content=error_body(
                "requests must reach the orchestrator through the sidecar; "
                f"the {PEER_HEADER} header is required",
                type_="invalid_request_error",
                param=None,
                code="peer_header_required",
            ),
        )
    return await call_next(request)


@app.middleware("http")
async def refuse_when_locked(request: Request, call_next):  # type: ignore[no-untyped-def]
    """Refuse every non-control request with a 503 while the orchestrator is locked.

    A panic (:func:`orchestrator.panic.lock`) drops the session key and closes the
    store engines, so no turn can be served until it is unlocked. Rather than let a
    request reach a disposed engine or a locked crypto module and surface an opaque
    500, this fails closed at the edge with the OpenAI error envelope (api.md section
    9, ``service_unavailable`` / ``orchestrator_locked``).

    The gate reads :func:`orchestrator.panic.is_locked`, not the panic flag alone: an
    encrypted store that booted with no session key is locked too, until the phone
    delivers the key.

    The health probes stay reachable so readiness can report the locked state, and
    the lock control plane stays reachable so the lock can be lifted; every other
    path is refused (issue #312).

    Arguments:
        request: The inbound request.
        call_next: The downstream ASGI handler.

    Returns:
        The downstream response, or a 503 envelope when locked and not exempt.
    """
    if panic.is_locked() and request.url.path not in _LOCK_EXEMPT_PATHS:
        return _locked_response()
    return await call_next(request)


def _locked_response() -> JSONResponse:
    """Return the 503 error envelope for a request refused while locked (issue #312).

    Returns:
        A 503 JSON response carrying the OpenAI ``service_unavailable`` /
        ``orchestrator_locked`` envelope.
    """
    return JSONResponse(
        status_code=503,
        content=error_body(
            "the orchestrator is locked; unlock it with the session key to serve turns",
            type_="service_unavailable",
            param=None,
            code="orchestrator_locked",
        ),
    )


# A key rotation (issue #468) answers 503 on every path but these: the health probes, the
# lock control plane (a panic must still win), and the rotation route itself (a second
# rotate gets its own 409). None of them is counted as in flight.
# A confirm is exempt too so it answers its own 409 (the gate would say 503); it is still
# peer-authenticated and refused while locked.
_ROTATION_EXEMPT_PATHS = _LOCK_EXEMPT_PATHS | frozenset(
    {"/v1/rotate-key", "/v1/rotate-key/confirm"}
)


def _rotation_response() -> JSONResponse:
    """Return the retryable 503 for a request refused while the store key rotates.

    Returns:
        A 503 envelope, code ``rotation_in_progress``, with ``Retry-After``.
    """
    return JSONResponse(
        status_code=503,
        headers={"Retry-After": str(_ROTATION_RETRY_AFTER_S)},
        content=error_body(
            "the store key is being rotated; retry shortly",
            type_="service_unavailable",
            param=None,
            code="rotation_in_progress",
        ),
    )


_ROTATION_RETRY_AFTER_S = 2


def _lacks_required_peer(scope: Scope) -> bool:
    """Return whether the peer-header backstop will refuse this request (it has no peer)."""
    if scope["path"] in _PEER_EXEMPT_PATHS or not require_peer_header():
        return False
    name = PEER_HEADER.lower().encode("latin-1")
    return not any(key == name and value.strip() for key, value in scope.get("headers", []))


class RotationGate:
    """Pure ASGI gate: refuse while a key rotation runs, and count requests in flight.

    It is not ``BaseHTTPMiddleware`` on purpose: that returns once the response headers
    are sent, so a streamed turn would look finished while it still reads and writes the
    store. Here the count is held until the app has sent the whole body. The check and
    the increment have no ``await`` between them, so a rotation that begins afterwards
    always sees the request in :func:`orchestrator.key_rotation.drain`. It is the
    outermost layer, so a refused request never reaches the others. This is a second
    reason beside the panic lock; it sets no panic flag and drops no key.
    """

    def __init__(self, app: Callable[[Scope, Receive, Send], Awaitable[None]]) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope["path"] in _ROTATION_EXEMPT_PATHS:
            await self.app(scope, receive, send)
            return
        if _lacks_required_peer(scope):
            # The peer check answers 403 before any handler runs, so this request touches
            # nothing; saying "rotating" here would tell a stranger that a rotation runs.
            await self.app(scope, receive, send)
            return
        if key_rotation.in_progress():
            await _rotation_response()(scope, receive, send)
            return
        key_rotation.request_started()
        try:
            await self.app(scope, receive, send)
        finally:
            key_rotation.request_finished()


app.add_middleware(RotationGate)


# The projects/chats/messages management surface (data-and-rest.md section 4),
# separate from the OpenAI-compatible completion surface below. It resolves the
# process store lazily so it tracks the same `store` swapped in by tests.
app.include_router(rest_router)

# The memory management surface (memory.md section 7): the CRUD the phone and
# mac-app drive to view, edit, and forget stored memories. Like the rest router it
# resolves the process `memory_store` lazily, so it tracks the store swapped in by
# tests and is independent of whether request-time recall is enabled.
app.include_router(memory_router)

# The audit retention and privacy surface (tools.md section 7.4): the owner reads
# the posture, exports the trail, and clears it. Like the routers above it resolves
# the process audit log lazily, so it tracks the log swapped in by tests.
app.include_router(audit_router)

# The OpenAI-compatible audio surface (audio.md section 5): speech-to-text
# transcription over the streaming Opus uplink or a multipart body. Kept in its
# own module so the HTTP layer stays thin and recognition lives behind the
# SttClient boundary.
app.include_router(audio_router)

# The fused voice turn (audio.md section 7): STT to the LLM to TTS in one
# server-side pipeline, so the first sentence is spoken while the model is still
# generating. Two correlated HTTP streams per turn (the SSE drive POST and the
# audio downlink GET) live behind their own module to keep the HTTP layer thin.
app.include_router(voice_router)

# The model-management surface (issue #226): pick and pin a single active model
# that serves every turn, list installed/loaded models, and download new ones. It
# resolves the process model client and prefs lazily, so a test swap is honored.
app.include_router(models_router)

# The model-fitness evaluation surface (issue #379): POST /v1/eval/run streams the
# suite's per-cell progress and final scorecard as NDJSON. It is a /v1 route, so
# the enforce_peer_header backstop above applies to it like the other surfaces.
app.include_router(eval_router)

# Client-side store encryption (issue #311). Read the on/off switch and, on the
# local bring-up path, an optional base64 key from the environment before the store
# is opened, so the encrypted column types encrypt from the first write. The
# canonical key source is the paired phone over the transport, which calls
# crypto.unlock; encryption on with no key yet is a valid, fail-closed locked state.
crypto.configure_from_env()

# The process-wide store, selected from DATABASE_URL: a migrated SQLite file by
# default (native posture), Postgres in the container variant, or the in-memory
# store for throwaway runs (DATABASE_URL=memory). build_store applies the Alembic
# schema when first used (the lifespan builds it at startup), never at import, so
# importing this module from a script opens and migrates nothing.
store: ChatStore = cast("ChatStore", Lazy(build_store))

# Model configuration and the real backend, constructed once from config. Tests
# override get_model_client with a deterministic in-process fake.
model_config = load_model_config()
_model_client: ModelClient = OllamaModelClient(model_config.base_url, api_key=model_config.api_key)

# The persisted model pick (issue #226). Picking a model pins it resident; the choice
# is written here so it survives a restart. selected_model() reads it each turn, and
# the lifespan pins the resolved model on startup.
model_prefs = ModelPrefs(load_model_prefs_path())

# The packaged cross-model comparison (#418), read once at import. None when the
# file is missing or unreadable; the server then has no recommendation to show. The
# directory is kept so startup can say which one it read.
_eval_data_dir = eval_data_dir()
packaged_comparison: PackagedComparison | None = load_comparison(_eval_data_dir)


def _build_memory_stack() -> tuple[MemoryStore, MemoryRetriever | None]:
    """Build the process memory store and its recall retriever together.

    The store backs the management surface (memory.md section 7): a user views,
    edits, and forgets memories independent of the chat store. It is durable and
    selected by ``DATABASE_URL`` exactly as the chat and audit stores are
    (:func:`~orchestrator.sql_memory.build_memory_store`), so memories survive a
    restart; a throwaway run points ``DATABASE_URL`` at ``memory``. When recall is
    off (the default, memory.md section 5) the store is index-free, since with no
    embedder there is nothing to index and nothing to recall.

    When a deployment opts in (``SOTTO_MEMORY_ENABLED``), the store and the
    retriever share one embedder and one scope-filtered vector index, so a create
    over the management API embeds into exactly the index the per-turn recall
    reads, and a delete pulls the vector from it (issue #83).

    Returns:
        The process memory store, and the retriever or None when recall is off.
    """
    config = load_memory_retrieval_config()
    # Fail loud rather than silently weaken the posture: recall reads the
    # plaintext-derived memory_vec index, so it must stay off under store encryption
    # until the vector index is encrypted too (issue #311).
    crypto.assert_recall_safe(config.enabled)
    if not config.enabled:
        return build_memory_store(), None
    embedder = OllamaEmbedder.from_config(load_embedding_config())
    index = build_vector_index()
    store = build_memory_store(embedder=embedder, index=index)
    retriever = MemoryRetriever(embedder=embedder, index=index, store=store, config=config)
    return store, retriever


# The process-wide memory store and retriever, constructed once from config. The
# retriever is None when the feature is off (the default), so the recall call site
# is a cheap no-op. The REST handlers resolve the store lazily off this module, so
# a test that swaps `memory_store` is honored on the next request.
# Config only, no store opened: recall under store encryption still fails at import.
crypto.assert_recall_safe(load_memory_retrieval_config().enabled)
_memory_stack: Lazy[tuple[MemoryStore, MemoryRetriever | None]] = Lazy(_build_memory_stack)
memory_store: MemoryStore = cast("MemoryStore", Lazy(lambda: _memory_stack.resolve()[0]))
_memory_retriever: MemoryRetriever | None = (
    cast("MemoryRetriever", Lazy(lambda: _memory_stack.resolve()[1]))
    if load_memory_retrieval_config().enabled
    else None
)

# The deployment-wide memory auto-capture switch (memory.md section 5). Off by
# default; a per-project override can still enable capture for one project, so the
# capture call site resolves this base against the project's overrides per turn.
_capture_config = CaptureConfig(enabled=load_capture_enabled())


def _build_tool_channel(
    sidecar_socket: str | None, audit: AuditLog | None
) -> SidecarControlChannel | None:
    """Build the phone control channel from config, or None when it is not configured.

    The channel round-trips client-side tool calls to the phone over the sidecar's
    tool-control stream (tools.md section 3). Construction opens no connection and
    needs no live phone or sidecar, so the channel is safe to build at import; the
    lifespan starts its attach loop, and a client call resolves to ``unavailable``
    until a stream attaches.

    Arguments:
        sidecar_socket: The sidecar control-socket path, or None to leave the phone
            channel off (a client tool then resolves to unavailable).
        audit: The append-only audit trail, so each phone ``caps.report`` is
            recorded as a permission-grant snapshot (tools.md sections 4.3, 7.2), or
            None to leave the grant trail unwritten.

    Returns:
        The control channel, or None when no sidecar socket is configured.
    """
    if sidecar_socket is None:
        return None
    client = SidecarClient(sidecar_socket)
    return SidecarControlChannel(
        client.attach_control,
        audit=audit,
        on_gated_change=lambda: _reanchor_for_caps(),
        on_caps_report=lambda peer_id, caps: _persist_caps(peer_id, caps),
    )


# Strong references to the in-flight saves of a phone's capability report.
_caps_saves: set[asyncio.Task[None]] = set()


def _persist_caps(peer_id: str, caps: PeerCaps) -> None:
    """Store a phone's changed ``caps.report`` so a restart can warm the block its turns render.

    The channel's report hook: it runs inside the control stream's reader, so it only starts the
    save. A locked store (a panic, or encryption with no key yet) is skipped: the report stays in
    memory and the next change after the unlock is stored. A failure is logged by type and never
    reaches the stream.

    Arguments:
        peer_id: The phone's verified endpoint id.
        caps: The report's capability keys and Shizuku flag (no contact or device identifier).
    """
    if _store_locked():
        return
    task = asyncio.get_running_loop().create_task(_save_caps(peer_id, caps))
    _caps_saves.add(task)
    task.add_done_callback(_caps_saves.discard)


async def _save_caps(peer_id: str, caps: PeerCaps) -> None:
    """Write one phone's report through the store, off the event loop."""
    try:
        await store_call(store.save_peer_caps, peer_id, caps)
    except Exception as exc:
        logger.warning("storing the phone's capability report failed: %s", type(exc).__name__)


def _restore_caps() -> None:
    """Give the control channel the reports a previous run stored, before the first anchor.

    Blocking (one small read): startup and unlock call it through the thread pool. It does
    nothing while the store is locked (an unlock calls it again), and a failed read only logs.
    """
    channel = _control_channel()
    if channel is None or _store_locked():
        return
    try:
        reports = store.load_peer_caps()
    except Exception as exc:
        logger.warning("reading the stored phone capability reports failed: %s", type(exc).__name__)
        return
    channel.restore_caps(reports)


def _control_channel() -> SidecarControlChannel | None:
    """Return the process dispatcher's phone control channel, if it has one.

    Read at call time, so a test that swaps ``_tool_dispatcher`` is honored.
    """
    channel = getattr(_tool_dispatcher, "channel", None)
    return channel if isinstance(channel, SidecarControlChannel) else None


def _caps_report(peer_id: str | None) -> tuple[set[str], bool] | None:
    """Read a peer's ``caps.report`` for the turn's tool gate, or None.

    The last report stands while a reconnected phone has not yet sent its new one, so
    a turn in that gap renders the tool block the warm sent
    (:meth:`~orchestrator.tools_channel.SidecarControlChannel.prompt_caps_report`).

    Arguments:
        peer_id: The turn's verified peer, or None for the only attached phone.

    Returns:
        The phone's ``(granted, shizuku)``, or None with no channel or no report.
    """
    channel = _control_channel()
    return channel.prompt_caps_report(peer_id) if channel is not None else None


def _build_tool_dispatcher(audit: AuditLog | None = None) -> SidecarToolDispatcher | None:
    """Build the process tool dispatcher from config, or None when tools are off.

    Off by default: a tool call is then surfaced to the client rather than executed
    server-side. When enabled, the dispatcher runs server-side tools in-process
    (web_search when a SearXNG URL is configured) and routes client-side tools to
    the phone over the sidecar control channel, which is built only when a sidecar
    socket is configured. Without one, a client tool resolves to unavailable
    (tools.md section 3).

    Arguments:
        audit: The audit trail passed on to the phone control channel so each
            ``caps.report`` is recorded (tools.md section 7.2), or None.

    Returns:
        The dispatcher, or None when tool dispatch is disabled.
    """
    config = load_tools_config()
    if not config.enabled:
        return None
    server_tools: dict[str, ServerToolFn] = {}
    if config.searxng_url:
        server_tools["web_search"] = web_search_executor(SearxngBackend(config.searxng_url))
    channel = _build_tool_channel(config.sidecar_socket, audit)
    return SidecarToolDispatcher(server_tools=server_tools, channel=channel)


# Audit retention and privacy posture (tools.md section 7.4), resolved once at
# import. Off by default: the trail keeps nothing and, when a window is set,
# records metadata only unless debug mode opts into argument content.
_audit_config = load_audit_config()


def _audit_log_enabled() -> bool:
    """Whether the process audit log records anything (a config check, no store opened)."""
    return load_tools_config().enabled and _audit_config.retention.records


def _build_audit_log() -> AuditLog | None:
    """Build the process audit log honoring the tools switch and retention posture.

    Returns None (so the write path skips the append entirely) when tool dispatch
    is off or when ``SOTTO_AUDIT_RETENTION`` is ``off`` (tools.md section 7.4).
    Otherwise the durable backend is wrapped in a
    :class:`~orchestrator.audit.MetadataScrubbingAuditLog` that drops argument
    values to null unless audit debug mode is on, so the privacy split is enforced
    at the one write point.

    Returns:
        The wrapped audit log, or None when nothing should be recorded.
    """
    if not _audit_log_enabled():
        return None
    return MetadataScrubbingAuditLog(build_audit_log(), debug=_audit_config.debug)


# The process-wide audit log and tool dispatcher. Both are gated on tool dispatch
# being enabled (off by default), so the endpoints pass no dispatcher and the loop
# stays a single model step. The audit log is additionally gated on retention being
# on (off by default, tools.md 7.4), built first and threaded into the dispatcher's
# control channel, so every dispatched call is recorded (tools.md section 3.7) and
# every phone caps.report snapshot is too (section 7.2).
_audit_log: AuditLog | None = (
    cast("AuditLog", Lazy(_build_audit_log)) if _audit_log_enabled() else None
)
_tool_dispatcher = _build_tool_dispatcher(_audit_log)

# The process-wide sync change log (sync.md section 12), selected from DATABASE_URL
# like the stores above. It is the fourth durable engine a panic must close, and it
# owns the ``epoch`` a lock/restore regenerates so the phone forces a full resync
# (sync.md section 8). Built here so the panic controller can reach it even before
# the sync REST surface (issue #280) is wired.
sync_store: SyncStore = cast("SyncStore", Lazy(build_sync_store))


async def _project_published(change: Change) -> None:
    """Mirror a change the hub accepted onto ``tool_policy`` (its ``on_applied`` hook).

    Delegates to the sync acceptor, which knows the Mac's device id once the sidecar
    has answered. Read at call time, so a test that swaps ``sync_acceptor`` is
    honored. With no acceptor (no sidecar socket configured) there is no device id
    to tell a phone's record from the Mac's, so nothing is projected here; the
    acceptor's startup reconcile writes it on the next start that has one.

    Arguments:
        change: A change the log accepted as the winner, or a cascade tombstone.
    """
    acceptor = sync_acceptor
    if acceptor is not None:
        await acceptor.project(change)


# The process-wide sync fan-out (sync.md section 6.3): every phone session registers
# with it, and the Mac's own writes publish through it so they reach the log, the
# ``tool_policy`` projection, and every open session in ``seq`` order.
sync_hub = SyncHub(sync_store, on_applied=_project_published)


def _build_sync_acceptor() -> SyncAcceptor | None:
    """Build the phone sync acceptor, or None when no sidecar socket is configured.

    The acceptor serves ``sotto/sync/1`` whenever ``SOTTO_SIDECAR_SOCKET`` is set,
    independent of ``SOTTO_TOOLS_ENABLED``: sync carries chats, projects and
    memories as well as tool switches. Construction opens no connection; the
    lifespan starts it, and it waits for a sidecar that comes up later.

    Returns:
        The acceptor over the process stores, or None without a sidecar socket.
    """
    socket = load_tools_config().sidecar_socket
    if socket is None:
        return None
    return SyncAcceptor(lambda: SidecarClient(socket), sync_store, sync_hub, store)


sync_acceptor: SyncAcceptor | None = _build_sync_acceptor()


def _pause_sync_acceptor() -> None:
    """Close live sync sessions and refuse new ones for a panic lock (a panic closer)."""
    acceptor = sync_acceptor
    if acceptor is not None:
        acceptor.pause()


def _pause_background_work() -> None:
    """Stop the running background model job for a panic lock (a panic closer).

    Registered before the store closers, so a note extraction or pre-warm in flight
    is cancelled (and queued again) before the stores it reads and writes close.
    """
    background_work.pause_for_panic()


def _resume_sync_acceptor() -> None:
    """Serve sync sessions again once the orchestrator is unlocked."""
    acceptor = sync_acceptor
    if acceptor is not None:
        acceptor.resume()


def _close_memory_stack() -> None:
    """Close the process memory store through the shared stack (a panic closer).

    ``memory_store`` is a holder over ``_memory_stack`` and nothing at startup reads
    through it, so closing the holder would skip an engine the retriever opened.
    Close the stack's store instead; a stack never built closes nothing.
    """
    if _memory_stack.built:
        _memory_stack.resolve()[0].close()


def _register_panic_teardown() -> None:
    """Register the store teardown and sync-epoch bump the panic lock runs (issue #312).

    A panic (:func:`orchestrator.panic.lock`) drops the in-RAM key, regenerates the
    sync epoch, and closes every durable engine so the encrypted volume can be
    unmounted. This wires the four process stores (chat, memory, audit, sync) and
    the sync epoch into that controller once at import (without opening any), after
    pausing the sync acceptor so no phone session keeps using a store that is closing,
    and after stopping the background model job that is running, for the same reason.
    The audit log is optional (off by default), so its closer is registered only when
    it exists.
    """
    # The stores are lazy holders: ``close`` on a holder that was never built closes
    # nothing and builds nothing, but ``bump_epoch`` is looked up through it, so wrap it.
    sync_log = sync_store
    panic.register_epoch_bumper(lambda: sync_log.bump_epoch())
    # First, so the live sync sessions are told to stop before their stores close.
    panic.register_closer(_pause_sync_acceptor)
    # Then the background model work, so a running job stops before its stores close.
    panic.register_closer(_pause_background_work)
    panic.register_closer(store.close)
    panic.register_closer(_close_memory_stack)
    panic.register_closer(sync_store.close)
    if _audit_log is not None:
        panic.register_closer(_audit_log.close)


_register_panic_teardown()


def _recording_argument_content() -> bool:
    """Whether the live trail is actually persisting argument content (PII).

    The active state the app and startup log announce (tools.md section 7.4). It is
    stricter than the config intent :attr:`AuditConfig.recording_argument_content`:
    argument values are kept only when a trail is actually built, so debug mode over
    a disabled-tools or ``off``-retention deployment (no ``_audit_log``) records
    nothing and must not raise a PII warning.

    Returns:
        True only when a log exists and debug mode is recording into it.
    """
    return _audit_log is not None and _audit_config.recording_argument_content


# Name of the implicit project a stock client with no sotto routing falls back to.
DEFAULT_PROJECT_NAME = "default"

# Cached id of the default project, resolved lazily on first use.
_default_project_id: str | None = None

# Page size when scanning every project for an existing default on a cold start.
_DEFAULT_LOOKUP_PAGE_SIZE = 200

# Invariant: on an empty store, concurrent first resolutions create exactly one default.
_default_project_lock = threading.Lock()


def default_project() -> Project:
    """Return the default project, reusing the stored one across restarts.

    A stock OpenAI SDK client that knows nothing about sotto projects sends no
    project id, so its turns fall back to this single implicit project (api.md
    section 7.3). The id is cached process-wide and recreated if the backing store
    no longer has it (for example after a test swaps in a fresh store). On a cold
    start the store is searched for an existing default project before creating
    one, so a restart does not mint a new "default" each time.

    Returns:
        The default project.
    """
    global _default_project_id
    with _default_project_lock:
        if _default_project_id is not None:
            existing = store.get_project(_default_project_id)
            if existing is not None:
                return existing
        project = _oldest_default_project() or store.create_project(DEFAULT_PROJECT_NAME)
        _default_project_id = project.id
        return project


def default_project_id() -> str | None:
    """Return the default project's id without creating the project.

    The REST layer flags the default project (``is_default``) and treats its chats
    as "not in a project". Reading a listing must not mint a project, so unlike
    :func:`default_project` this only finds one: the cached id while that project
    still exists, else the stored default, which it then caches. A cached project
    deleted since (the Mac's Projects pane can delete it) is never trusted, so a
    remaining duplicate default is flagged, and refused a share, at once.

    Returns:
        The default project's id, or None when the store has none.
    """
    global _default_project_id
    with _default_project_lock:
        if _default_project_id is not None and store.get_project(_default_project_id) is None:
            _default_project_id = None
        if _default_project_id is None:
            found = _oldest_default_project()
            if found is not None:
                _default_project_id = found.id
        return _default_project_id


def _oldest_default_project() -> Project | None:
    """Find the oldest project named as the default, across every page of projects.

    Duplicates left by earlier restarts are not deleted or merged here; the oldest
    one is simply the one that is used.

    Returns:
        The default project with the earliest ``created_at``, or None if there is none.
    """
    oldest: Project | None = None
    cursor: str | None = None
    while True:
        page = store.list_projects(limit=_DEFAULT_LOOKUP_PAGE_SIZE, cursor=cursor)
        for project in page.items:
            if project.name != DEFAULT_PROJECT_NAME:
                continue
            if oldest is None or project.created_at < oldest.created_at:
                oldest = project
        if page.next_cursor is None:
            return oldest
        cursor = page.next_cursor


def _resolve_routing(
    request: ChatCompletionRequest,
    *,
    project_header: str | None,
    chat_header: str | None,
    new_chat_title: str | None = None,
    origin: ChatOrigin = "app",
) -> tuple[Project, str | None, bool]:
    """Resolve the project and chat a turn belongs to (api.md section 7).

    A header wins over the matching body field; a header/body disagreement is an
    ``id_conflict``. An absent project falls back to the configured default
    project; an absent chat creates a new one via ``ChatStore.create_chat``, unless
    the request opted out of persistence with ``store: false`` (api.md 7.5), in
    which case no chat is created and the resolved chat is None. A named chat that
    exists resolves to its own project, even when the request named another one
    (the chat was moved). An unknown project or an unknown chat is a 404 either
    way: a bad id is a client bug whether or not the turn will be recorded.

    Arguments:
        request: The parsed request body, carrying optional ``project_id`` /
            ``chat_id`` fallbacks and the ``store`` opt-out.
        project_header: The ``X-Sotto-Project-Id`` header value, or None.
        chat_header: The ``X-Sotto-Chat-Id`` header value, or None.
        new_chat_title: The title to give a chat this turn creates (the stand-in
            from the first message, #396), or None to create it untitled.
        origin: Where the turn came from (api.md 7.8); a chat a ``wake`` turn
            creates starts hidden.

    Returns:
        The resolved ``(project, chat_id, created)`` triple, where ``chat_id`` is
        None for a stateless turn that resolved no chat and ``created`` says
        whether this turn created the chat. The project object is returned (not
        just its id) so the caller can thread its instructions
        into the turn without a second store lookup.

    Raises:
        APIError: 400 ``id_conflict`` on a header/body disagreement, 404
            ``project_not_found`` for an unknown project, or 404 ``chat_not_found``
            for an unknown chat.
    """
    project_id = _pick_id(project_header, request.project_id, field="project_id")
    chat_id = _pick_id(chat_header, request.chat_id, field="chat_id")

    # A store:false turn is not recorded, so it must not mint a chat it will never
    # write to (api.md 7.5). A chat the client did name is still resolved (and so
    # still 404s when unknown), because a bad id is a client bug either way. Only an
    # explicit false opts out: absent and null both mean unset, hence stateful.
    if request.store is False and chat_id is None:
        return _resolve_project(project_id), None, False
    project, resolved = resolve_project_chat(
        project_id, chat_id, new_chat_title=new_chat_title, origin=origin
    )
    return project, resolved, chat_id is None


def _resolve_project(project_id: str | None) -> Project:
    """Resolve the project a turn belongs to (api.md section 7.3, rules 3 and 4).

    An absent id falls back to the configured default project so a stock client
    with no sotto awareness still works; an unknown id is a 404 rather than a
    silent fallback, so a typo does not quietly answer from the wrong project.

    Arguments:
        project_id: The canonical project id, or None to use the default project.

    Returns:
        The resolved project.

    Raises:
        APIError: 404 ``project_not_found`` for an unknown project.
    """
    if project_id is None:
        return default_project()
    resolved = store.get_project(project_id)
    if resolved is None:
        raise _project_not_found(project_id)
    return resolved


def _project_not_found(project_id: str) -> APIError:
    """Build the 404 for a turn routed to a project that does not exist.

    Arguments:
        project_id: The project id that was not found.

    Returns:
        The 404 ``project_not_found`` APIError naming ``project_id``.
    """
    return APIError(
        status_code=404,
        message=f"project '{project_id}' does not exist",
        type_="not_found",
        param="project_id",
        code="project_not_found",
    )


def resolve_project_chat(
    project_id: str | None,
    chat_id: str | None,
    *,
    new_chat_title: str | None = None,
    origin: ChatOrigin = "app",
) -> tuple[Project, str]:
    """Resolve a project and chat from already-canonical ids (api.md section 7).

    Shared by the chat surface (after ``_resolve_routing`` reconciles the header and
    body channels) and the voice turn (whose only id channel is the query string).
    An absent project falls back to the configured default; an absent chat creates a
    new one via ``ChatStore.create_chat``. An unknown project, or an unknown chat, is
    a 404. A named chat that exists resolves to the project it is in now, whatever
    project the request named: a chat moved on another device keeps working for a
    client still bound to its old project, and the echoed project id rebinds it
    (api.md 7.3 rule 4).

    A chat always comes back, created if needed. The one caller that must not create
    one (the ``store: false`` completion) short-circuits in ``_resolve_routing``
    before reaching here.

    Arguments:
        project_id: The resolved project id, or None to use the default project.
        chat_id: The resolved chat id, or None to create a fresh chat.
        new_chat_title: The title a freshly created chat starts with, or None.
        origin: Where the turn came from (api.md 7.8). A chat created for a
            ``wake`` turn starts hidden from the chat list; an existing chat keeps
            its own origin.

    Returns:
        The resolved ``(project, chat_id)`` pair. The project object is returned so
        the caller can thread its instructions into the turn
        without a second store lookup.

    A project deleted between its lookup and the chat's creation is a 404 when the
    client named it. When the client named none, the deleted project was the
    default one, an id the client never saw, so the default is resolved once more
    (which recreates it) and the chat is created there.

    Raises:
        APIError: 404 ``project_not_found`` for an unknown project, including a
            named one deleted between its lookup and the chat's creation, or 404
            ``chat_not_found`` for an unknown chat.
    """
    if chat_id is not None:
        return _named_chat_project(project_id, chat_id), chat_id

    project = _resolve_project(project_id)
    try:
        chat_id = _create_turn_chat(project, new_chat_title, origin)
    except KeyError as exc:
        if project_id is not None:
            raise _project_not_found(project.id) from exc
        project = _resolve_project(None)
        try:
            chat_id = _create_turn_chat(project, new_chat_title, origin)
        except KeyError as again:
            raise _project_not_found(project.id) from again
    return project, chat_id


def _named_chat_project(project_id: str | None, chat_id: str) -> Project:
    """Resolve the project of a chat the request named (api.md 7.3 rule 4).

    The chat wins over the named project: a chat that exists runs in the project it
    is in now, so a client whose binding still names the project the chat was moved
    out of keeps the conversation going. A chat that does not exist, or that is in
    no project, is a 404 ``chat_not_found``; a named project is still checked
    first in that case, so an unknown project keeps its own 404.

    Arguments:
        project_id: The project the request named, or None.
        chat_id: The chat the request named.

    Returns:
        The project the chat is in.

    Raises:
        APIError: 404 ``project_not_found`` when the chat cannot be resolved and
            the named project does not exist, else 404 ``chat_not_found`` when the
            chat does not exist or is in no project.
    """
    chat = store.get_chat(chat_id)
    if chat is not None and chat.project_id is not None:
        project = store.get_project(chat.project_id)
        if project is not None:
            return project
    if project_id is not None:
        _resolve_project(project_id)
    raise APIError(
        status_code=404,
        message=f"chat '{chat_id}' does not exist",
        type_="not_found",
        param="chat_id",
        code="chat_not_found",
    )


def _create_turn_chat(project: Project, title: str | None, origin: ChatOrigin) -> str:
    """Create the chat a turn starts, hidden when the wake overlay sent the turn.

    Arguments:
        project: The project the chat belongs to.
        title: The title it starts with, or None.
        origin: Where the turn came from (api.md 7.8).

    Returns:
        The new chat's id.

    Raises:
        KeyError: If the project was deleted since it was resolved.
    """
    return store.create_chat(
        project.id, title=title, origin=origin, hidden=origin == WAKE_ORIGIN
    ).id


# A phone-chosen turn id (api.md 7.7): a ULID or a hyphenated UUID fits.
_TURN_ID_PATTERN = re.compile(r"[0-9A-Za-z-]{8,64}")


def _check_turn_id(value: str | None) -> str | None:
    """Return the ``X-Sotto-Turn-Id`` header's value, refusing a malformed one.

    The id is advisory correlation only: it is copied onto every ``tool.invoke`` of
    the turn so the phone can match a confirmation request to the voice turn it
    sent (tools.md 3.2). It grants nothing.

    Arguments:
        value: The header value, or None when the header is absent.

    Returns:
        The turn id, or None when the header is absent. A blank or whitespace-only
        value is treated as absent, as for the routing headers (``_pick_id``), so a
        proxy that injects an empty header does not fail the turn.

    Raises:
        APIError: 400 ``invalid_turn_id`` when a non-blank value is not 8 to 64
            ASCII letters, digits, or hyphens.
    """
    if value is None or not value.strip():
        return None
    if _TURN_ID_PATTERN.fullmatch(value) is None:
        raise APIError(
            status_code=400,
            message="X-Sotto-Turn-Id must be 8 to 64 letters, digits, or hyphens",
            type_="invalid_request_error",
            param="X-Sotto-Turn-Id",
            code="invalid_turn_id",
        )
    return value


def _check_think(raw: str | None) -> bool:
    """Return whether the ``X-Sotto-Think`` header asks for reasoning, refusing a bad value.

    Arguments:
        raw: The header value, or None when the header is absent.

    Returns:
        True for ``1``, ``true`` or ``yes`` (case-insensitive, trimmed); False when
        the header is absent or blank.

    Raises:
        APIError: 400 ``invalid_think`` for any other non-blank value.
    """
    if raw is None or not raw.strip():
        return False
    if raw.strip().lower() in {"1", "true", "yes"}:
        return True
    raise APIError(
        status_code=400,
        message="X-Sotto-Think must be 1, true, or yes",
        type_="invalid_request_error",
        param="X-Sotto-Think",
        code="invalid_think",
    )


def _origin_from_header(value: str | None) -> ChatOrigin:
    """Return where a turn came from, from its ``X-Sotto-Origin`` header (api.md 7.8).

    Only the phone's wake overlay sends the header, with the value ``wake``. A chat
    such a turn creates starts hidden, and the turn does not promote a hidden chat
    by itself (``chat_organization``).

    Arguments:
        value: The header value, or None when the header is absent.

    Returns:
        ``"wake"`` for a wake turn, else ``"app"``. A blank or whitespace-only value
        is treated as absent, as for the other ``X-Sotto-*`` headers.

    Raises:
        APIError: 400 ``invalid_origin`` for any other non-blank value.
    """
    if value is None or not value.strip():
        return "app"
    if value.strip() != WAKE_ORIGIN:
        raise APIError(
            status_code=400,
            message=f"X-Sotto-Origin must be '{WAKE_ORIGIN}' when present",
            type_="invalid_request_error",
            param="X-Sotto-Origin",
            code="invalid_origin",
        )
    return WAKE_ORIGIN


def _pick_id(header: str | None, body: str | None, *, field: str) -> str | None:
    """Choose the canonical id between header and body (api.md section 7.3).

    The header is canonical and wins when both are present; a disagreement is a
    client bug surfaced as ``id_conflict`` rather than silently resolved.

    Arguments:
        header: The header-supplied id, or None.
        body: The body-supplied id, or None.
        field: The field name, used in the conflict message and ``param``.

    Returns:
        The chosen id, or None when neither channel supplied one. A blank or
        whitespace-only value is treated as absent, so a proxy that injects an
        empty header falls back to the default rather than 404ing on an empty id.

    Raises:
        APIError: 400 ``id_conflict`` when header and body disagree.
    """
    header = header.strip() if header is not None and header.strip() else None
    body = body.strip() if body is not None and body.strip() else None
    if header is not None and body is not None and header != body:
        raise APIError(
            status_code=400,
            message=f"{field} disagrees between header and body",
            type_="invalid_request_error",
            param=field,
            code="id_conflict",
        )
    return header if header is not None else body


def selected_model() -> str:
    """Return the model sotto runs, resolved on every call.

    The model picked in an app wins, then ``SOTTO_MODEL``, then the recommended
    model from the packaged evaluation data.

    Returns:
        The backend tag every turn is sent to.
    """
    return resolve_selected_model(
        persisted=model_prefs.get_active(),
        configured=load_model_config().model,
        recommended=recommended_tag(packaged_comparison),
    )


def get_model_client() -> ModelClient:
    """Provide the process-wide model client.

    Returns:
        The configured model client. Overridden in tests via
        app.dependency_overrides to inject a deterministic fake.
    """
    return _model_client


@app.get("/health")
async def health() -> dict[str, str]:
    """Report service liveness and version.

    Liveness only: this never calls the model backend, so it succeeds even when
    the engine is down. Use ``/health/ready`` to learn whether a turn can be
    served. Authentication is the iroh peer identity enforced at the sidecar
    against ``SOTTO_TRUST_STORE`` (see the module docstring); this probe requires
    no token and never returns 401/403.

    Returns:
        A mapping with the service status and current package version.
    """
    return {"status": "ok", "version": __version__}


@app.get("/health/ready")
async def health_ready(
    client: ModelClient = Depends(get_model_client),
    stt: SttClient = Depends(get_stt_client),
) -> JSONResponse:
    """Report whether the model backend can actually serve a turn.

    Distinct from plain liveness (``/health``): this calls ``ModelClient.health()``
    and reports the verdict, so "is the server up" and "can the server serve a
    turn" are independently observable. A healthy backend yields 200
    ``{"status": "ready"}``; an unreachable one yields 503 with the OpenAI error
    envelope (api.md section 9, ``upstream_error`` / ``model_backend_unavailable``).

    Once a pin of the model in use has started (at startup, or by a switch), a 200
    also carries ``model``: its tag, its ``state`` (``loading`` while the pin runs,
    ``loaded``, or ``failed`` with a fixed ``code``) and ``ready``, true only once it
    is loaded. This route is peer-exempt, so it never carries an exception's text
    (which can name the backend URL); the full reason is in the server log. A model
    still loading or that failed to load does not turn the answer into a 503: the
    backend can serve, and Ollama loads the model on demand.

    Peer authentication is enforced upstream at the iroh sidecar against the trust
    store (``SOTTO_TRUST_STORE``) before any HTTP byte reaches this app, so it is
    out of scope here: the readiness path introduces no bearer-token scheme and
    never returns 401/403 (api.md section 3.1, transport.md section 5.2).

    Arguments:
        client: The model client, injected via dependency for testability.

    Returns:
        A 200 JSON ``{"status": "ready"}`` (plus ``model`` once a pin has started)
        when the backend is reachable, a 503 ``orchestrator_locked`` envelope when
        the orchestrator is locked, or a 503 ``model_backend_unavailable`` envelope
        when the backend is unreachable.
    """
    # A locked orchestrator cannot serve a turn no matter how healthy the backend
    # is, so readiness reports the lock before touching the model (issue #312). The
    # store engines are closed while locked; probing further would only surface an
    # opaque error.
    if panic.is_locked():
        return _locked_response()
    if await client.health():
        content: dict[str, object] = {"status": "ready", "stt_available": await stt_available(stt)}
        status = pin_status()
        if status is not None:
            model: dict[str, object] = {
                "name": status.model,
                "state": status.state,
                "ready": status.state == "loaded",
            }
            if status.code is not None:
                model["code"] = status.code
            content["model"] = model
        return JSONResponse(status_code=200, content=content)
    return JSONResponse(
        status_code=503,
        content={
            "error": {
                "message": "model backend is unreachable",
                "type": "upstream_error",
                "param": None,
                "code": "model_backend_unavailable",
            }
        },
    )


class UnlockRequest(BaseModel):
    """The body of an unlock request: the session key to hold again (issue #312).

    Arguments:
        key: The base64 (standard alphabet) encoding of the 32-byte session key,
            supplied by the paired phone. Omitted when field-level encryption is off,
            in which case unlocking only clears the panic flag.
    """

    key: str | None = Field(default=None)


@app.post("/v1/lock")
async def lock_orchestrator() -> JSONResponse:
    """Panic-lock the orchestrator (issue #312).

    Drops the in-RAM session key, regenerates the sync ``epoch`` so the phone forces
    a full resync (sync.md section 8), and closes the durable store engines so the
    encrypted volume can be unmounted. Thereafter every turn is refused with a 503
    until :func:`unlock_orchestrator` is called. Idempotent: locking an already-locked
    orchestrator is a harmless no-op that stays locked.

    The trigger is owned by the local mac-app supervisor (or an OS panic script),
    which reaches this loopback endpoint with no iroh peer identity, so the path is
    exempt from the peer-header backstop.

    Returns:
        A 200 JSON ``{"status": "locked"}``.
    """
    await run_in_threadpool(panic.lock)
    return JSONResponse(status_code=200, content={"status": "locked"})


@app.post("/v1/unlock")
async def unlock_orchestrator(request: UnlockRequest) -> JSONResponse:
    """Lift a panic lock, holding the session key again (issue #312).

    Restores the in-RAM key (when supplied), regenerates the sync ``epoch`` a second
    time (a lock/restore is exactly the ``seq``-rewinding event section 8 guards
    against), and clears the locked flag so turns are served again. Disposing the
    engines on lock did not make them unusable; SQLAlchemy reconnects lazily once the
    volume is remounted, so no store rebuild is needed.

    Arguments:
        request: The unlock body carrying the optional base64 session key.

    Returns:
        A 200 JSON ``{"status": "unlocked"}``.

    Raises:
        APIError: 400 ``key_required`` when encryption is on but no key is held and
            none was supplied, or ``invalid_key`` when the supplied key is malformed;
            409 ``key_mismatch`` when encryption is on and the key does not open the
            store's canary or sealed data (nothing is held, the lock stays).
    """
    # A rotation owns the key and the store until it ends: an unlock now could resume the
    # sync acceptor mid-rewrite, or put the old key back over the new one (issue #468).
    switches = key_rotation.generation()
    _refuse_unlock_during_rotation()
    raw_key: bytes | None = None
    if request.key is not None:
        try:
            raw_key = _decode_session_key(request.key)
        except ValueError as exc:
            raise APIError(
                status_code=400,
                message=str(exc),
                type_="invalid_request_error",
                param="key",
                code="invalid_key",
            ) from exc
    if raw_key is not None and crypto.encryption_enabled():
        try:
            await run_in_threadpool(unlock_check.prove_offered_key, store, raw_key)
        except key_rotation.RotationInProgressError as exc:
            # A rotation began after the proof read the store: no canary repair lands in one.
            raise _unlock_during_rotation_error() from exc
        except unlock_check.KeyMismatchError as exc:
            raise APIError(
                status_code=409,
                message=str(exc),
                type_="invalid_request_error",
                param="key",
                code="key_mismatch",
            ) from exc
    try:
        await run_in_threadpool(functools.partial(_hold_key_unless_rotated, raw_key, switches))
    except key_rotation.RotationInProgressError as exc:
        raise _unlock_during_rotation_error() from exc
    except crypto.SessionKeyUnavailableError as exc:
        raise APIError(
            status_code=400,
            message=str(exc),
            type_="invalid_request_error",
            param="key",
            code="key_required",
        ) from exc
    if not key_rotation.in_progress():
        # A rotation that began meanwhile resumes the acceptor itself when it ends.
        _resume_sync_acceptor()
    if raw_key is not None and crypto.encryption_enabled():
        # The key opened the live canary, so a pre-rotation copy sealed with another key
        # has done its job (issue #468). Best effort, loud, never undoes the unlock.
        await run_in_threadpool(key_rotation.discard_copy_after_unlock, store, raw_key)
    await store_call(_restore_caps)
    _anchor_once_unlocked()
    return JSONResponse(status_code=200, content={"status": "unlocked"})


def _unlock_during_rotation_error() -> APIError:
    """Return the 409 an unlock or confirm gets while the store key rotates."""
    return APIError(
        status_code=409,
        message="a store key rotation is running or just finished; retry shortly",
        type_="invalid_request_error",
        param=None,
        code="rotation_in_progress",
        headers={"Retry-After": str(_ROTATION_RETRY_AFTER_S)},
    )


def _refuse_unlock_during_rotation() -> None:
    """Raise the rotation 409 when a rotation is running."""
    if key_rotation.in_progress():
        raise _unlock_during_rotation_error()


def _hold_key_unless_rotated(raw_key: bytes | None, switches: int) -> None:
    """Run :func:`panic.unlock` unless a rotation started or switched the key since ``switches``.

    Holds :data:`key_rotation.key_switch_lock`, which the rotation's own key switch also
    takes, so the key an unlock proved against the old canary can never be put back after
    the rotation committed.

    Arguments:
        raw_key: The proven key, or None.
        switches: :func:`key_rotation.generation` when the unlock began.

    Raises:
        key_rotation.RotationInProgressError: When a rotation is running or has switched.
    """
    with key_rotation.key_switch_lock:
        if key_rotation.in_progress() or key_rotation.generation() != switches:
            raise key_rotation.RotationInProgressError
        if (
            raw_key is None
            and crypto.encryption_enabled()
            and key_rotation.held_key_is_stale(store)
        ):
            # A keyless unlock (the Mac app's empty field) must not lift the lock over a
            # held key that no longer opens the store. Drop it; the unlock then answers
            # key_required like any keyless unlock on a Mac holding no key.
            logger.warning("unlock: the held store key does not open the canary; dropped it")
            crypto.lock()
        panic.unlock(raw_key)


class RotateKeyRequest(BaseModel):
    """The body of a key rotation request (issue #468).

    Arguments:
        old_key: Base64 (standard alphabet) of the 32-byte key the Mac holds now.
        new_key: Base64 (standard alphabet) of the 32-byte key to seal the store under.
    """

    old_key: str
    new_key: str


def _rotation_key(value: str, param: str) -> bytes:
    """Decode one rotation key, answering ``400 invalid_key`` naming ``param`` on a bad one."""
    try:
        return _decode_session_key(value)
    except ValueError as exc:
        raise APIError(
            status_code=400,
            message=f"{param} must be base64 of exactly 32 bytes",
            type_="invalid_request_error",
            param=param,
            code="invalid_key",
        ) from exc


@app.post("/v1/rotate-key")
async def rotate_store_key(request: RotateKeyRequest) -> JSONResponse:
    """Re-encrypt the whole store under a new key, verified, in one transaction (issue #468).

    Peer-authenticated like the other data-plane routes: unlike ``/v1/unlock`` it is in
    neither the peer-exempt nor the lock-exempt set, so a locked store answers
    ``503 orchestrator_locked`` before this body runs. While it works every other path
    answers ``503 rotation_in_progress`` (:class:`RotationGate`); background work and the
    sync acceptor are paused and requests already in flight are waited for first. The
    commit is the point of no return: the process key switches to the new key at once,
    then the sync epoch is bumped (a failed bump is logged, not an error, since the store
    is already rotated and the phone must be told so).

    Arguments:
        request: The old and new keys.

    Returns:
        A 200 JSON ``{"status": "rotated"}``.

    Raises:
        APIError: 400 ``invalid_key`` (malformed or equal keys); 409
            ``encryption_disabled``; 409 ``key_mismatch`` (``old_key`` is not the held
            key); 409 ``rotation_in_progress``; 503 ``busy_retry`` (requests did not
            drain; nothing changed); 503 ``orchestrator_locked`` (a panic lock landed
            mid-rewrite; rolled back); 500 ``rotation_failed`` (rolled back).
    """
    old_key = _rotation_key(request.old_key, "old_key")
    new_key = _rotation_key(request.new_key, "new_key")
    if hmac.compare_digest(old_key, new_key):
        raise APIError(
            status_code=400,
            message="new_key must differ from old_key",
            type_="invalid_request_error",
            param="new_key",
            code="invalid_key",
        )
    if not crypto.encryption_enabled():
        raise APIError(
            status_code=409,
            message="store encryption is off; there is no key to rotate",
            type_="invalid_request_error",
            param=None,
            code="encryption_disabled",
        )
    # No await between the claim and the key check, so a wrong key never closes the gate
    # for anyone else to see.
    if not key_rotation.begin():
        raise APIError(
            status_code=409,
            message="a key rotation is already running",
            type_="invalid_request_error",
            param=None,
            code="rotation_in_progress",
        )
    if not crypto.key_matches(old_key):
        key_rotation.end()
        raise APIError(
            status_code=409,
            message="old_key does not match the key this orchestrator holds",
            type_="invalid_request_error",
            param="old_key",
            code="key_mismatch",
        )
    # Shielded: a client that disconnects must not cancel a rotation half way.
    await asyncio.shield(asyncio.ensure_future(_run_rotation(old_key, new_key)))
    return JSONResponse(status_code=200, content={"status": "rotated"})


def _quiesce_for_rotation() -> None:
    """Stop the sync acceptor and background model work (blocking; run in a worker thread)."""
    _pause_sync_acceptor()
    _pause_background_work()


def _refuse_if_locked() -> None:
    """Abort the rotation when a panic lock landed meanwhile (before the copy and the commit)."""
    if panic.is_locked():
        raise key_rotation.RotationAbortedError("locked during the rotation")


def _locked_during_rotation_error() -> APIError:
    """Return the 503 for a panic lock that landed during a rotation (nothing changed)."""
    return APIError(
        status_code=503,
        message="the orchestrator was locked during the rotation; nothing changed",
        type_="service_unavailable",
        param=None,
        code="orchestrator_locked",
    )


def _busy_error(message: str) -> APIError:
    """Return the retryable 503 for a rotation that could not quiesce the store."""
    return APIError(
        status_code=503,
        message=message,
        type_="service_unavailable",
        param=None,
        code="busy_retry",
        headers={"Retry-After": str(_ROTATION_RETRY_AFTER_S)},
    )


def _switch_key_after_commit(new_key: bytes) -> None:
    """Hold the new key and let writers seal again (blocking; run in a worker thread).

    Under a panic lock no key is held. A panic that lands between the check and the
    switch is caught by the second look: the key is dropped again, so a lock never
    leaves a key resident.

    Arguments:
        new_key: The key the store is now sealed under.
    """
    if panic.is_locked():
        logger.warning(
            "the store key was rotated while a panic lock was on; unlock with the NEW key"
        )
        key_rotation.switch_key(new_key, hold=False)
        return
    key_rotation.switch_key(new_key)
    if panic.is_locked():
        crypto.lock()


def _lock_after_failed_switch() -> None:
    """Drop the held key after a committed rotation could not switch to the new one.

    The store is sealed under the new key. Holding the old one would seal fresh writes
    under it, so the Mac locks instead (``503 orchestrator_locked``, sync paused) and the
    phone's deliverer sends the new key, which opens the canary. A failing lock is logged;
    the answer stays ``200``. If dropping the key fails too, a guarded ``panic.lock()`` is
    the backstop: it sets the panic flag before it touches the key, so the middleware still
    answers ``503`` and the sync acceptor stays paused although the old key is still held.
    """
    try:
        crypto.lock()
    except Exception:
        logger.error(
            "key rotation could not drop the held key after a failed switch", exc_info=True
        )
        try:
            panic.lock()
        except Exception:
            logger.error(
                "key rotation could not run the panic lock backstop; the panic flag is set",
                exc_info=True,
            )


async def _run_rotation(old_key: bytes, new_key: bytes) -> None:
    """Quiesce, rotate, switch the held key, bump the epoch, then reopen (issue #468).

    The caller already holds the rotation flag, so the gate is refusing other requests.
    After the drain the rotation waits for detached sync writes and background store
    threads, then makes :func:`crypto.encrypt` refuse so a straggler that still binds
    fails instead of sealing under the old key. The flag, the refusal and the acceptor
    are released whatever happens.

    Arguments:
        old_key: The held key, already verified.
        new_key: The key to seal the store under.

    Raises:
        APIError: See :func:`rotate_store_key`.
    """
    try:
        await run_in_threadpool(_quiesce_for_rotation)
        if not await key_rotation.drain():
            raise _busy_error("requests are still running; retry the rotation shortly")
        if panic.is_locked():
            raise _locked_during_rotation_error()
        if not await key_rotation.wait_idle(sync_hub.wait_idle, wait_store_calls):
            raise _busy_error("store writes are still running; retry the rotation shortly")
        if panic.is_locked():
            raise _locked_during_rotation_error()
        crypto.pause_sealing()
        try:
            await run_in_threadpool(
                functools.partial(
                    key_rotation.rotate_store,
                    store,
                    old_key,
                    new_key,
                    before_copy=_refuse_if_locked,
                    before_commit=_refuse_if_locked,
                )
            )
        except key_rotation.RotationAbortedError as exc:
            raise _locked_during_rotation_error() from exc
        except key_rotation.RotationFailedError as exc:
            # The message names a column and a count, never a value or a key.
            logger.error("key rotation failed and was rolled back: %s", exc)
            raise APIError(
                status_code=500,
                message=f"the key rotation failed and was rolled back ({exc}); "
                "the old key still works",
                type_="server_error",
                param=None,
                code="rotation_failed",
            ) from exc
        except Exception as exc:
            # The engines hide bound parameters, so the traceback carries no envelope text.
            logger.error("key rotation failed and was rolled back", exc_info=True)
            raise APIError(
                status_code=500,
                message="the key rotation failed and was rolled back; the old key still works",
                type_="server_error",
                param=None,
                code="rotation_failed",
            ) from exc
        # Committed: the store is sealed under the new key, so the process must hold it now.
        # From here nothing may raise: the phone discards its new key on any answer but a
        # 200, and the store can no longer be opened with the old one.
        try:
            await run_in_threadpool(_switch_key_after_commit, new_key)
        except Exception:
            logger.error(
                "key rotation committed but the held key could not be switched; "
                "the Mac locked itself until the phone delivers the NEW key",
                exc_info=True,
            )
            _lock_after_failed_switch()
        try:
            if panic.is_locked():
                # A panic landed after the commit: it already bumped the epoch and disposed
                # the engines, and the unlock bumps again. A bump now would reconnect them.
                # A panic landing between this check and the bump itself is not excluded
                # (the same window every request has); the unlock bumps again then too.
                logger.warning("key rotation committed under a panic lock; epoch bump skipped")
            else:
                await run_in_threadpool(panic.bump_epoch)
        except Exception:
            logger.error(
                "key rotation committed but the sync epoch could not be bumped; "
                "the phone may not full-resync",
                exc_info=True,
            )
    finally:
        _release_after_rotation()


def _release_after_rotation() -> None:
    """Lift the sealing refusal, the rotation flag and the sync pause, each on its own.

    A failing step is logged and never raised, so one failure cannot skip the others and
    cannot turn a committed rotation into a ``500`` (or replace the error of a rolled-back
    one). The log names the step only, never a key or an envelope.
    """
    steps: list[tuple[str, Callable[[], None]]] = [
        ("sealing resume", crypto.resume_sealing),
        ("rotation flag release", key_rotation.end),
        ("sync acceptor resume", _resume_sync_acceptor_unless_locked),
        ("owed prompt anchor", _anchor_once_unless_locked),
    ]
    for name, step in steps:
        try:
            step()
        except Exception:
            logger.error("key rotation could not finish the %s", name, exc_info=True)


def _anchor_once_unless_locked() -> None:
    """Run the anchor a rotation parked, unless the store is still locked (an unlock runs it)."""
    if not _store_locked():
        _anchor_once_unlocked()


def _resume_sync_acceptor_unless_locked() -> None:
    """Serve sync sessions again unless a panic lock is on."""
    if not panic.is_locked():
        _resume_sync_acceptor()


class ConfirmRotationRequest(BaseModel):
    """The body of a rotation confirmation (issue #468).

    Arguments:
        key: Base64 (standard alphabet) of the 32-byte key the phone now holds as active.
        probe: When true, only check the key; never delete the pre-rotation copy.
    """

    model_config = ConfigDict(extra="forbid")

    key: str
    probe: StrictBool = False


@app.post("/v1/rotate-key/confirm")
async def confirm_key_rotation(request: ConfirmRotationRequest) -> JSONResponse:
    """Prove the new key and delete the pre-rotation copy (issue #468).

    The phone calls this once it has promoted the new key and backed it up. Unlike
    ``/v1/unlock`` it changes nothing about the session: no epoch bump, no acceptor
    resume, no key put back. It is peer-authenticated and refused while locked.

    With ``probe`` set it runs the same checks but never deletes the copy (the phone uses
    it to learn whether the Mac holds a pending key before the new key is backed up).

    Arguments:
        request: The key to prove, and whether this is a non-deleting probe.

    Returns:
        A 200 JSON ``{"status": "confirmed"}``, also when no copy was pending; with
        ``probe``, ``{"status": "verified"}`` and the copy is untouched.

    Raises:
        APIError: 400 ``invalid_key``; 409 ``key_mismatch`` (not the held key, or it does
            not open the live canary; the copy is untouched); 409 ``rotation_in_progress``;
            500 ``copy_not_deleted`` (the file could not be removed; remove it by hand).
    """
    key = _rotation_key(request.key, "key")
    _refuse_unlock_during_rotation()
    mismatch = APIError(
        status_code=409,
        message="key does not match the key this orchestrator holds",
        type_="invalid_request_error",
        param="key",
        code="key_mismatch",
    )
    if not crypto.key_matches(key):
        raise mismatch
    if not await run_in_threadpool(key_rotation.canary_opens, store, key):
        raise mismatch
    if request.probe:
        return JSONResponse(status_code=200, content={"status": "verified"})
    if not await run_in_threadpool(key_rotation.discard_copy_after_unlock, store, key):
        _refuse_unlock_during_rotation()
        raise APIError(
            status_code=500,
            message="the pre-rotation copy could not be deleted; remove it by hand",
            type_="server_error",
            param=None,
            code="copy_not_deleted",
        )
    return JSONResponse(status_code=200, content={"status": "confirmed"})


def _decode_session_key(key_b64: str) -> bytes:
    """Decode a base64 session key, rejecting a malformed or wrong-length value.

    Arguments:
        key_b64: Base64 (standard alphabet) of the 32-byte session key.

    Returns:
        The 32 raw key bytes.

    Raises:
        ValueError: When the value is not valid base64 or not 32 bytes.
    """
    try:
        raw = base64.b64decode(key_b64, validate=True)
    except (ValueError, base64.binascii.Error) as exc:  # type: ignore[attr-defined]
        raise ValueError("session key is not valid base64") from exc
    if len(raw) != 32:
        raise ValueError(f"session key must decode to 32 bytes, got {len(raw)}")
    return raw


def _persist_user_message(
    chat_id: str | None,
    history: list[ModelMessage],
    *,
    origin: ChatOrigin = "app",
    turn_id: str | None = None,
) -> None:
    """Persist the incoming user turn to the resolved chat before generation.

    Appends the latest user message in the request to the chat resolved for this
    turn, before the agent loop runs, so an interrupted turn (a barge-in) still
    records what the user said (data-and-rest.md section 6). Only the most recent
    user message is persisted; earlier messages are replayed history the client
    already owns, not new turns. If the request carries no user message there is
    nothing to record.

    A recorded message is also counted as a turn on the chat (:func:`record_user_turn`).
    With a ``turn_id`` the message is stored once per chat (api.md 7.7): a retry of a
    turn whose message is already there stores nothing and counts nothing.

    Arguments:
        chat_id: The resolved chat the turn belongs to, or None for a stateless
            ``store: false`` turn, which records nothing (api.md 7.5).
        history: The chronological turn history, ending in the incoming user turn.
        origin: Where the turn came from (api.md 7.8).
        turn_id: The client's id for the turn, or None for an unkeyed turn.
    """
    if chat_id is None:
        return
    latest_user = _latest_user_text(history)
    if latest_user is None:
        return
    if turn_id is None:
        store.append_message(chat_id, Message(role="user", content=latest_user))
    else:
        _, created = store.append_turn_message(
            chat_id, Message(role="user", content=latest_user, turn_id=turn_id)
        )
        if not created:
            return
    record_user_turn(chat_id, origin=origin)


def _wall_clock() -> float:
    """Return the turn path's wall-clock time, as a Unix timestamp.

    The one clock behind a chat's recorded activity and its notes sessions, so the
    gap that ends a session is measured on the same clock that stamped the last
    turn. Tests replace it to move time.

    Returns:
        The current Unix time in seconds.
    """
    return time.time()


def session_notes_block(project_id: str | None, chat_id: str | None, *, record: bool) -> str | None:
    """Return the project notes block a turn's system message carries (agent-loop.md 7).

    A chat keeps the block its notes session started with, so its system message
    stays byte-identical while notes change. A turn that starts a new session
    (:func:`~orchestrator.chat_organization.needs_notes_session`) renders the current
    notes and freezes them on the chat (:meth:`ChatStore.start_notes_session`, under
    the project lock). Call it before the turn's user message is recorded.

    A turn that records nothing (``store: false``) freezes nothing: it uses the
    chat's block while its session is still open, else the current notes. So does a
    turn with no chat. A chat in the default project, which is in no project,
    carries no notes.

    Arguments:
        project_id: The turn's resolved project, or None.
        chat_id: The turn's resolved chat, or None for a chatless turn.
        record: Whether the turn is recorded on its chat.

    Returns:
        The notes block, or None when there are no live notes to show, the turn is
        in the default project, or the chat was deleted while its session started.
    """
    if project_id is None or project_id == default_project_id():
        return None
    now = _wall_clock()
    chat = store.get_chat(chat_id) if chat_id is not None else None
    if chat is not None and not needs_notes_session(chat, now):
        return chat.notes_block
    if chat is None or not record:
        return render_notes_block(store.list_notes(project_id))
    try:
        return store.start_notes_session(chat.id, at=now)
    except KeyError:
        # Deleted since it was read; storing the turn's message fails on it next.
        return None


def record_user_turn(chat_id: str, *, origin: ChatOrigin) -> None:
    """Count a stored user turn on its chat, which may promote a hidden chat.

    Moves the chat to the front of the list (its last activity is now) and applies
    the promotion rules in :mod:`orchestrator.chat_organization`: a turn from the
    app promotes a hidden chat at once, and a wake turn promotes it on reaching
    :data:`~orchestrator.chat_organization.PROMOTE_AFTER_USER_TURNS` turns. The
    fused voice turn calls it too, as an app turn. The chat becomes the one the
    re-anchor after background work warms again (:func:`_remember_recent_chat`).

    Arguments:
        chat_id: The chat the user message was just stored on.
        origin: Where the turn came from.

    Raises:
        KeyError: If the chat was deleted since the message was stored.
    """
    store.record_turn(
        chat_id,
        at=_wall_clock(),
        promote_if_app_turn=origin != WAKE_ORIGIN,
        promote_after_user_turns=PROMOTE_AFTER_USER_TURNS,
    )
    _remember_recent_chat(chat_id)


def _latest_user_text(history: list[ModelMessage]) -> str | None:
    """Return the newest user message with content: the one a turn records.

    Arguments:
        history: The chronological turn history.

    Returns:
        That message's text, or None when the request carries no user text.
    """
    latest = next((m for m in reversed(history) if m.role == "user" and m.content), None)
    return latest.content if latest is not None else None


def _turn_activity(collector: ActivityCollector, model: str) -> list[dict[str, object]]:
    """Return a turn's activity as stored: settled items, then the served item.

    A still-running item is stored as failed ("Interrupted"), so no stored row ever
    replays as live.

    Arguments:
        collector: The turn's collector.
        model: The backend tag that served the turn.

    Returns:
        Wire-shaped items in first-seen order, the ``served`` item last.
    """
    now = time.time()
    return _activity_wire(collector.settled(now=now), model, now=now)


def _activity_wire(
    settled: list[ActivityItem], model: str, *, now: float
) -> list[dict[str, object]]:
    """Render settled items plus the served item (last) as wire dicts.

    Arguments:
        settled: The turn's settled activity items, in first-seen order.
        model: The backend tag that served the turn.
        now: Unix seconds stamped on the served item as both start and end. Pass
            the same reading that settled ``settled``.

    Returns:
        Wire-shaped items in order, the ``served`` item last.
    """
    return [item_to_wire(item) for item in [*settled, served_item(model, now=now)]]


def _persist_assistant_message(
    chat_id: str | None,
    text: str,
    finish_reason: str | None = None,
    *,
    activity: list[dict[str, object]] | None = None,
) -> None:
    """Persist a completed assistant reply to the resolved chat.

    Appends the assistant message to the chat resolved for this turn (api.md
    section 7). Called only after a turn completes, never on a partial (api.md
    section 8.3 persistence note).

    Arguments:
        chat_id: The resolved chat the reply belongs to, or None for a stateless
            ``store: false`` turn, which records nothing (api.md 7.5).
        text: The full assistant reply text.
        finish_reason: Why the reply ended, kept so a retried turn replays it.
        activity: The turn's settled activity items from ``_turn_activity``, or None.
    """
    if chat_id is None:
        return
    store.append_message(
        chat_id,
        Message(role="assistant", content=text, finish_reason=finish_reason, activity=activity),
    )


async def _recall_memories(ctx: TurnContext, overrides: MemoryOverrides) -> list[str]:
    """Recall global memories to inject into a turn (memory.md section 6).

    Runs the process retriever against the latest user message and the chat's
    project scope, returning the memory strings for ``TurnContext.memories``. A
    disabled feature, a turn with no user text, or any recall failure degrades to
    no memories: recall is best-effort context and must never break the reply the
    user actually asked for.

    The owning project's overrides are resolved against the retriever's base config
    so a per-project control (memory.md section 5) governs this turn: a project can
    switch memory off or tighten recall without touching the deployment default.

    Recall embeds the query through a blocking Ollama round trip, so it is
    dispatched to a worker thread rather than run inline: a cold embed can take
    seconds, and running it on the event loop would stall every other in-flight
    request for that whole time.

    Arguments:
        ctx: The turn context, already carrying its resolved project and history.
        overrides: The owning project's per-project memory controls.

    Returns:
        The recalled memory strings, or an empty list when recall is off, has
        nothing to match, or failed.
    """
    # Read before recall, so a memory changed while this turn recalls (which clears
    # the memo) is never remembered in its note (memory.md section 6).
    ctx.memo_generation = turn_notes_generation()
    if _memory_retriever is None:
        return []
    latest_user = next((m for m in reversed(ctx.history) if m.role == "user" and m.content), None)
    if latest_user is None:
        return []
    config = resolve_memory_retrieval_config(_memory_retriever.config, overrides)
    recall = functools.partial(
        _memory_retriever.recall_texts,
        latest_user.content or "",
        project_id=ctx.project_id,
        config=config,
    )
    try:
        return await store_call(recall)
    except Exception:  # best-effort context never breaks the turn
        logger.warning("memory recall failed, continuing without memories", exc_info=True)
        return []


async def _capture_proposals(
    ctx: TurnContext,
    reply_text: str,
    overrides: MemoryOverrides,
    *,
    client: ModelClient,
    model: str,
) -> dict[str, object] | None:
    """Propose memories from a finished turn as a deliverable artifact (section 7).

    Runs after the turn's reply is complete: it appends the reply to the history,
    asks the model to extract durable facts (:func:`propose_memories`), and frames
    any proposals as the out-of-band ``sotto.memory.proposals`` artifact the SSE
    adapter emits. Nothing is written here; the phone confirms each proposal and
    POSTs it back to ``/v1/memories`` (memory.md section 7).

    The deployment-wide capture switch is overlaid with the owning project's
    ``auto_capture`` override, so a project can opt in (or out) independently. When
    the effective config is disabled the model is never consulted. Capture is a
    best-effort suggestion, so any failure degrades to no artifact rather than
    breaking the reply the user already received; the extraction runs on the same
    model that produced the reply.

    Arguments:
        ctx: The finished turn's context, carrying its history and project scope.
        reply_text: The full assistant reply, appended to the summarized history.
        overrides: The owning project's per-project memory controls.
        client: The model client to run the extraction completion on.
        model: The backend tag the turn ran on, reused for the extraction.

    Returns:
        The capture artifact when proposals were made, else None.
    """
    config = resolve_capture_config(_capture_config, overrides)
    if not config.enabled:
        return None
    # The whole step is guarded and time-bounded: capture is best-effort context,
    # so a failed extraction or a hung model call degrades to no artifact rather
    # than breaking a turn the user already received.
    try:
        history = [*ctx.history, ModelMessage(role="assistant", content=reply_text)]
        proposals = await asyncio.wait_for(
            propose_memories(
                history,
                project_id=ctx.project_id,
                model_client=client,
                model=model,
                config=config,
            ),
            timeout=_CAPTURE_TIMEOUT_SECONDS,
        )
    except Exception:  # a best-effort suggestion never breaks the turn
        logger.warning("memory capture failed, proposing nothing", exc_info=True)
        return None
    if not proposals:
        return None
    return proposals_to_artifact(proposals)


def _claim_untitled_chat(chat_id: str, stand_in: str) -> PendingTitle | None:
    """Give an existing chat its stand-in title if this turn is its first (#396).

    A chat qualifies when it has no title and no messages yet, which is how a chat
    made through ``POST /v1/chats`` without a title starts. The stand-in is written
    with the same compare-and-set the model title uses, so of two first turns racing
    on one chat only one claims it, and a rename that lands first wins. The write and
    the pending record are one step against a rename, so no rename can fall between
    them unrecorded.

    Arguments:
        chat_id: The existing chat the turn names.
        stand_in: The stand-in title from the turn's message.

    Returns:
        The pending title when this turn set the stand-in and should title the chat
        after the reply; None when the chat already has a title or earlier messages.
    """
    with pending_titles.writing():
        if store.list_messages(chat_id, limit=1).items:
            return None
        if not store.replace_chat_title(chat_id, None, stand_in):
            return None
        return pending_titles.begin(chat_id)


async def _title_new_chat(
    chat_id: str,
    stand_in: str,
    first_message: str,
    reply_text: str,
    *,
    pending: PendingTitle,
    client: ModelClient,
    model: str,
) -> None:
    """Give a chat this turn opened the model's title, if the stand-in is still set.

    Runs once the reply is done, on the turn's model and under its hold (#396). The
    model's answer replaces the stand-in only when no rename went through this
    process's ``PATCH`` route meanwhile (``pending.renamed``, which catches a rename to
    exactly the stand-in's words) and the chat still carries the stand-in, in one
    conditional write (which catches a writer in another process), so a rename made
    meanwhile always wins. A title is a
    convenience: a failure, a timeout, or an unusable answer only logs and keeps the
    stand-in, and never fails or holds up the turn past ``_TITLE_TIMEOUT_SECONDS``.

    Arguments:
        chat_id: The chat whose first message this turn stored.
        stand_in: The stand-in title the turn gave the chat.
        first_message: The user's message that opened the chat.
        reply_text: The assistant's reply to it.
        pending: The record of this pending title, ended here.
        client: The model client the turn ran on.
        model: The backend tag the turn ran on.
    """
    try:
        await _write_model_title(
            chat_id, stand_in, first_message, reply_text, pending, client, model
        )
    finally:
        pending.end()


async def _write_model_title(
    chat_id: str,
    stand_in: str,
    first_message: str,
    reply_text: str,
    pending: PendingTitle,
    client: ModelClient,
    model: str,
) -> None:
    """Generate the model title and swap it in. See :func:`_title_new_chat`.

    Arguments:
        chat_id: The chat whose first message this turn stored.
        stand_in: The stand-in title the turn gave the chat.
        first_message: The user's message that opened the chat.
        reply_text: The assistant's reply to it.
        pending: The record of this pending title.
        client: The model client the turn ran on.
        model: The backend tag the turn ran on.
    """
    try:
        title = await asyncio.wait_for(
            generate_title(client, model=model, first_message=first_message, reply=reply_text),
            timeout=_TITLE_TIMEOUT_SECONDS,
        )
    except Exception:  # a title never breaks the turn
        logger.warning("chat title failed, keeping the stand-in", exc_info=True)
        return
    if title is None:
        logger.info("chat title answer was not usable, keeping the stand-in")
        return
    if title == stand_in:
        return
    try:
        with pending_titles.writing():
            if pending.renamed:
                logger.info("chat was renamed before its title landed; leaving it")
                return
            if not store.replace_chat_title(chat_id, stand_in, title):
                logger.info("chat was renamed or deleted before its title landed; leaving it")
    except Exception:
        logger.warning("chat title could not be saved, keeping the stand-in", exc_info=True)


@app.post("/v1/chat/completions", response_model=ChatCompletionResponse)
async def chat_completions(
    request: ChatCompletionRequest,
    response: Response,
    client: ModelClient = Depends(get_model_client),
    x_sotto_project_id: str | None = Header(default=None),
    x_sotto_chat_id: str | None = Header(default=None),
    x_sotto_voice: str | None = Header(default=None),
    x_sotto_peer: str | None = Header(default=None),
    x_sotto_turn_id: str | None = Header(default=None),
    x_sotto_origin: str | None = Header(default=None),
    x_sotto_think: str | None = Header(default=None),
) -> ChatCompletionResponse | StreamingResponse:
    """Complete a chat conversation (api.md sections 5-8).

    Checks that the request names the served model (``"sotto"``), resolves the
    owning project/chat, then runs the conversation through the agent loop on the
    selected model. The response reports that model's backend tag. When
    ``stream`` is true the reply is a Server-Sent Events stream of
    ``chat.completion.chunk`` events (api.md section 8); otherwise the aggregated
    JSON response is returned. Both forms echo the resolved ids in the
    ``X-Sotto-Project-Id`` / ``X-Sotto-Chat-Id`` response headers (api.md 7.4).

    Arguments:
        request: The chat completion request body.
        response: The response object, used to set the echoed id headers on the
            non-streamed path.
        client: The model client, injected via dependency for testability.
        x_sotto_project_id: The canonical ``X-Sotto-Project-Id`` routing header.
        x_sotto_chat_id: The canonical ``X-Sotto-Chat-Id`` routing header.
        x_sotto_voice: Set when the reply will be spoken.
        x_sotto_peer: The verified peer the sidecar stamped, recorded on audited tool
            invocations.
        x_sotto_turn_id: The phone's own id for this turn (api.md 7.7), carried on
            every ``tool.invoke`` the turn dispatches, or None for a fresh id each.
        x_sotto_origin: ``wake`` when the phone's wake overlay sent the turn
            (api.md 7.8), which hides a chat it creates, or None.
        x_sotto_think: ``1``, ``true`` or ``yes`` to turn on the model's reasoning for
            this typed turn (api.md 7.7); ignored on a voice turn.

    Returns:
        An OpenAI-compatible chat completion response, or a streaming SSE response
        when ``stream`` is true.

    Raises:
        APIError: 400 ``messages_empty`` for empty messages, 400 ``invalid_turn_id``
            for a malformed ``X-Sotto-Turn-Id``, 400 ``invalid_origin`` for an
            ``X-Sotto-Origin`` other than ``wake``, 400 ``invalid_think`` for a bad
            ``X-Sotto-Think``, 404 ``model_not_found`` for a
            ``model`` other than ``"sotto"``, or the routing errors from
            ``_resolve_routing``.
    """
    if not request.messages:
        raise APIError(
            status_code=400,
            message="messages must not be empty",
            type_="invalid_request_error",
            param="messages",
            code="messages_empty",
        )
    # Refused before any routing side effect, so a bad id never leaves a chat behind.
    turn_id = _check_turn_id(x_sotto_turn_id)
    origin = _origin_from_header(x_sotto_origin)
    think = _check_think(x_sotto_think)
    voice = (x_sotto_voice or "").strip().lower() in {"1", "true", "yes"}

    history = [ModelMessage(role=m.role, content=m.content) for m in request.messages]
    # A client whose reply is spoken (the app's on-device voice mode) sets X-Sotto-Voice,
    # so the note on the user message says the reply will be spoken; the system message
    # is the same either way (agent-loop.md 7.1).
    ctx = TurnContext(
        chat_id=None,
        project_id=None,
        history=history,
        enabled_tools=[],
        disabled_tools=[],
        voice=voice,
        think=think and not voice,
        now=current_turn_now(),
    )

    # Check the requested model before any routing side effect (chat creation) so
    # an unknown model fails cleanly without leaving an orphan chat (api.md
    # section 6). Clients name the service, never a tag.
    if request.model != SERVED_MODEL_ALIAS:
        raise APIError(
            status_code=404,
            message=f"model '{request.model}' is not served; send \"{SERVED_MODEL_ALIAS}\"",
            type_="not_found",
            param="model",
            code="model_not_found",
        )
    # Read the selection once per turn: the loop, the capture extraction, and the
    # reported model all name the same tag even if the pick changes mid-turn. The turn
    # holds that tag until it ends, so a switch meanwhile defers unloading it; the hold
    # is taken in the same step as the read, so no switch can land between the two.
    #
    # Taking the lease also makes this a live turn: background model work (note
    # extraction, pre-warms) stops and waits until the lease is given back, however
    # the turn ends (the buffered return, the streamed last byte, or a failure).
    model = selected_model()
    background_work.turn_started()
    lease = model_usage.acquire(model, on_release=background_work.turn_finished)
    try:
        return await _complete_on_model(
            request,
            response,
            ctx,
            history,
            client=client,
            model=model,
            lease=lease,
            x_sotto_project_id=x_sotto_project_id,
            x_sotto_chat_id=x_sotto_chat_id,
            x_sotto_peer=x_sotto_peer,
            turn_id=turn_id,
            origin=origin,
        )
    except BaseException:
        lease.release()
        raise


@app.post("/v1/local-turns", response_model=LocalTurnResponse, status_code=201)
def post_local_turn(
    record: LocalTurnRequest,
    response: Response,
    x_sotto_project_id: str | None = Header(default=None),
    x_sotto_chat_id: str | None = Header(default=None),
    x_sotto_peer: str | None = Header(default=None),
    x_sotto_origin: str | None = Header(default=None),
) -> LocalTurnResponse:
    """Store an exchange the phone answered itself (api.md 7.9, fast-path design 2).

    The body is validated first (422), then the chat is resolved by the completion's
    own rules (:func:`resolve_project_chat`), then the exchange is stored once per
    ``(verified peer, turn_id)``: ``201`` for a record this call stored, ``200`` for
    one already held (a retry, or the loser of two sends racing). Both messages are
    stored at the phone's ``occurred_at`` clamped into the window the Mac trusts. The
    record is not a turn: it is not counted in ``user_turns``, never promotes a hidden
    chat, and makes no model call, so a wake chat of commands stays out of the list.

    Arguments:
        record: The validated record.
        response: The response object, for the status and the echoed id headers.
        x_sotto_project_id: The ``X-Sotto-Project-Id`` routing header.
        x_sotto_chat_id: The ``X-Sotto-Chat-Id`` routing header.
        x_sotto_peer: The verified peer the sidecar stamped; half the idempotency key.
        x_sotto_origin: ``wake`` when the phone's wake overlay sent it, which hides a
            chat the record creates.

    Returns:
        The record's turn id and the chat and project it is stored in.

    Raises:
        APIError: 400 ``invalid_origin``, or 404 ``chat_not_found`` /
            ``project_not_found`` as for a completion.
    """
    origin = _origin_from_header(x_sotto_origin)
    peer_id = normalize_peer(x_sotto_peer)
    ledger_peer = peer_id or ""

    held = store.get_local_turn_chat(ledger_peer, record.turn_id)
    if held is not None:
        return _local_turn_answer(record, response, held, status_code=200)

    project_id = _pick_id(x_sotto_project_id, None, field="project_id")
    named_chat = _pick_id(x_sotto_chat_id, None, field="chat_id")
    stand_in = fallback_title(record.user)
    _, chat_id = resolve_project_chat(
        project_id, named_chat, new_chat_title=stand_in, origin=origin
    )
    created_chat = named_chat is None
    if not created_chat and stand_in is not None:
        _give_stand_in_title(chat_id, stand_in)

    occurred_at = clamp_occurred_at(record.occurred_at, now=_wall_clock())
    try:
        stored = store.record_local_turn(
            chat_id,
            ledger_peer,
            record.turn_id,
            record.user,
            record.assistant,
            occurred_at=occurred_at,
        )
    except KeyError as exc:
        # The chat was deleted between its resolution and the write.
        raise APIError(
            status_code=404,
            message=f"chat '{chat_id}' does not exist",
            type_="not_found",
            param="chat_id",
            code="chat_not_found",
        ) from exc
    if not stored:
        # Another send of this record won the claim. A chat this call created for it
        # is an orphan; answer with the winner's chat.
        if created_chat:
            with contextlib.suppress(KeyError):
                store.delete_chat(chat_id)
        winner = store.get_local_turn_chat(ledger_peer, record.turn_id)
        return _local_turn_answer(record, response, winner or chat_id, status_code=200)

    _audit_local_turn(record, chat_id, peer_id, occurred_at)
    return _local_turn_answer(record, response, chat_id, status_code=201)


def _local_turn_answer(
    record: LocalTurnRequest, response: Response, chat_id: str, *, status_code: int
) -> LocalTurnResponse:
    """Build the answer to a local-turn record and echo its ids (api.md 7.4).

    Arguments:
        record: The record answered.
        response: The response to set the status and headers on.
        chat_id: The chat the record is stored in.
        status_code: 201 for a record this call stored, 200 for one already held.

    Returns:
        The answer body. The project is the chat's current one.
    """
    chat = store.get_chat(chat_id)
    project_id = chat.project_id if chat is not None else None
    response.status_code = status_code
    response.headers["X-Sotto-Chat-Id"] = chat_id
    if project_id is not None:
        response.headers["X-Sotto-Project-Id"] = project_id
    return LocalTurnResponse(turn_id=record.turn_id, chat_id=chat_id, project_id=project_id)


def _give_stand_in_title(chat_id: str, stand_in: str) -> None:
    """Give an existing untitled, empty chat the record's stand-in title.

    The same rule as a completion's first turn, without the model title that follows
    it: a record makes no model call. A chat with a title or with messages is left
    alone.

    Arguments:
        chat_id: The existing chat the record names.
        stand_in: The first words of the record's user text.
    """
    if not store.list_messages(chat_id, limit=1).items:
        store.replace_chat_title(chat_id, None, stand_in)


def _audit_local_turn(
    record: LocalTurnRequest, chat_id: str, peer_id: str | None, occurred_at: float
) -> None:
    """Audit the tool a stored record reports, and warn when policy would have refused it.

    The row is a phone-reported invocation (``source`` ``phone``): the phone ran the
    tool, so nothing was dispatched and no confirmation was asked. It is written only
    when a trail is kept (``SOTTO_AUDIT_RETENTION``). A disagreeing policy resolution
    (a chat-scope off the phone could not see) never refuses the record, since the
    action happened; it is logged.

    Arguments:
        record: The stored record.
        chat_id: The chat it was stored in.
        peer_id: The verified peer, or None.
        occurred_at: The clamped time the messages were stored at.
    """
    tool = record.tool
    if tool is None:
        return
    descriptor = next((d for d in TOOL_REGISTRY if d.name == tool.name), None)
    if descriptor is None:  # pragma: no cover - validated against the registry
        return
    chat = store.get_chat(chat_id)
    policy = store.resolve_tool_policy(
        project_id=chat.project_id if chat is not None else None, chat_id=chat_id
    )
    if not effective_enabled(descriptor, policy):
        logger.warning(
            "phone reported %s in chat %s, which the Mac's tool policy has switched off; stored it",
            tool.name,
            chat_id,
        )
    if _audit_log is None:
        return
    try:
        _audit_log.record_invocation(
            ToolInvocation(
                tool_name=tool.name,
                risk=descriptor.risk,
                executor="phone",
                status=tool.status,
                arguments=dict(tool.arguments),
                requires_confirmation=False,
                decision=None,
                error_code=tool.error_code,
                chat_id=chat_id,
                turn_id=record.turn_id,
                peer_id=peer_id,
                source="phone",
                created_at=occurred_at,
            )
        )
    except Exception:
        # The exchange is stored and a retry would answer 200 without auditing, so
        # failing the request would lose the record's ack for nothing.
        logger.exception("could not audit the phone-reported %s in chat %s", tool.name, chat_id)


class _LeaseReleasingStreamingResponse(StreamingResponse):
    """A streamed reply that releases its turn's model lease once it is fully sent.

    The body (the agent loop and the memory capture) runs after the handler returns,
    so the lease cannot be released in the handler. Releasing it here covers every
    way the response ends: completed, failed, or cut off by a client disconnect.

    Arguments:
        content: The body iterator.
        lease: The turn's model lease.
        media_type: The response media type.
        headers: The response headers.
        on_close: Called once sending ends however it ended, before the lease is
            released (forgets the turn's pending chat title, #396), or None.
    """

    def __init__(
        self,
        content: AsyncIterator[str],
        *,
        lease: ModelLease,
        media_type: str,
        headers: dict[str, str],
        on_close: Callable[[], None] | None = None,
    ) -> None:
        super().__init__(content, media_type=media_type, headers=headers)
        self._lease = lease
        self._on_close = on_close

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """Send the response, then release the lease however sending ended.

        Arguments:
            scope: The ASGI scope.
            receive: The ASGI receive channel.
            send: The ASGI send channel.
        """
        try:
            await super().__call__(scope, receive, send)
        finally:
            try:
                if self._on_close is not None:
                    self._on_close()
            finally:
                # Released even when the close hook raises: a leaked lease would hold
                # the model's unload and keep background work off until a restart.
                self._lease.release()


async def _complete_on_model(
    request: ChatCompletionRequest,
    response: Response,
    ctx: TurnContext,
    history: list[ModelMessage],
    *,
    client: ModelClient,
    model: str,
    lease: ModelLease,
    x_sotto_project_id: str | None,
    x_sotto_chat_id: str | None,
    x_sotto_peer: str | None = None,
    turn_id: str | None = None,
    origin: ChatOrigin = "app",
) -> ChatCompletionResponse | StreamingResponse:
    """Run a completion turn on ``model``, which the turn holds through ``lease``.

    A buffered turn releases the lease before returning; a streamed turn hands it
    to the response, which releases it after the last byte (memory capture
    included). The caller releases it if this raises.

    Arguments:
        request: The chat completion request body.
        response: The response object, for the echoed id headers.
        ctx: The turn context, routed here.
        history: The request's messages as model messages.
        client: The model client.
        model: The backend tag the turn runs on.
        lease: The turn's hold on ``model``.
        x_sotto_project_id: The ``X-Sotto-Project-Id`` routing header.
        x_sotto_chat_id: The ``X-Sotto-Chat-Id`` routing header.
        x_sotto_peer: The ``X-Sotto-Peer`` header the sidecar stamped, or None.
        turn_id: The validated ``X-Sotto-Turn-Id``, or None.
        origin: Where the turn came from, from ``X-Sotto-Origin`` (api.md 7.8).

    Returns:
        The aggregated completion, or the streamed SSE response.
    """
    # The turn that stores a chat's first message titles it (#396): at once with the
    # first words of that message, then with the model's title after the reply. That
    # is a chat this turn creates, or an existing chat that has no title and no
    # messages yet (the phone's New chat makes one through POST /v1/chats). store:false
    # records nothing, and a chat with a title or with earlier turns is never retitled.
    first_message = _latest_user_text(history)
    stand_in = fallback_title(first_message) if first_message is not None else None
    project, chat_id, created = _resolve_routing(
        request,
        project_header=x_sotto_project_id,
        chat_header=x_sotto_chat_id,
        new_chat_title=stand_in,
        origin=origin,
    )
    # The pending record lets a rename win even when it equals the stand-in. A chat
    # this turn created cannot be renamed before its id is echoed, so it is recorded
    # right after creation; an existing chat is recorded in the same step as its claim.
    pending: PendingTitle | None = None
    if (
        chat_id is not None
        and request.store is not False
        and stand_in is not None
        and first_message is not None
    ):
        pending = (
            pending_titles.begin(chat_id) if created else _claim_untitled_chat(chat_id, stand_in)
        )
    title_chat: Callable[[str], Awaitable[None]] | None = None
    if (
        pending is not None
        and chat_id is not None
        and stand_in is not None
        and first_message is not None
    ):
        title_chat = functools.partial(
            _title_new_chat,
            chat_id,
            stand_in,
            first_message,
            pending=pending,
            client=client,
            model=model,
        )
    try:
        return await _run_routed_turn(
            request,
            response,
            ctx,
            history,
            project=project,
            chat_id=chat_id,
            title_chat=title_chat,
            pending=pending,
            client=client,
            model=model,
            lease=lease,
            peer_id=normalize_peer(x_sotto_peer),
            turn_id=turn_id,
            origin=origin,
        )
    except BaseException:
        # The response never formed (or the buffered turn failed), so no title is
        # coming: forget the pending record. Ending it twice is a no-op.
        if pending is not None:
            pending.end()
        raise


_turn_gate = TurnGate()
"""Serializes requests that share a ``(chat, turn id)`` (api.md 7.7)."""

_TURN_GATE_WAIT_S = 30.0
"""How long a retry waits for the attempt still running under its turn id."""


class _StoreToolLedger:
    """The tool-call record of one keyed turn, kept in the chat store (#445).

    Arguments:
        chat_id: The chat the turn is recorded on.
        turn_id: The client's turn id.
    """

    def __init__(self, chat_id: str, turn_id: str) -> None:
        self._chat_id = chat_id
        self._turn_id = turn_id
        self._recorded: dict[int, TurnToolCall] | None = None
        self._consumed: set[int] = set()

    def _load(self) -> dict[int, TurnToolCall]:
        """Read the turn's recorded calls once; the gate keeps other writers out."""
        if self._recorded is None:
            self._recorded = store.list_turn_tool_calls(self._chat_id, self._turn_id)
        return self._recorded

    def recall(self, index: int, call: ToolCall) -> ToolResult | None:
        """Return a recorded result for the same tool and arguments, each used once per run.

        The record at ``index`` is tried first, then any other unused one, so a
        rerun that reorders its calls (or whose earlier calls shifted) still finds
        each result by content and never reuses one twice.
        """
        recorded = self._load()
        for position in [index, *sorted(p for p in recorded if p != index)]:
            stored = recorded.get(position)
            if position in self._consumed or stored is None:
                continue
            if stored.tool_name == call.name and stored.arguments == call.arguments:
                self._consumed.add(position)
                return ToolResult(
                    status=stored.status,  # type: ignore[arg-type]
                    output=stored.output,
                    error=stored.error,
                    decision=stored.decision,  # type: ignore[arg-type]
                )
        return None

    def record(self, index: int, call: ToolCall, result: ToolResult) -> None:
        """Record a result that reached a definite outcome; skip any other.

        A record already at ``index`` (a different call from an earlier run) is
        kept: the new call goes to the next free index, so a third run still finds
        the first call's result.
        """
        if result.status not in LEDGER_STATUSES:
            return
        recorded = self._load()
        slot = index if index not in recorded else max(recorded) + 1
        record = TurnToolCall(
            tool_name=call.name,
            arguments=dict(call.arguments),
            status=result.status,
            output=result.output,
            error=result.error,
            decision=result.decision,
        )
        store.put_turn_tool_call(self._chat_id, self._turn_id, slot, record)
        recorded[slot] = record
        self._consumed.add(slot)


async def _run_routed_turn(
    request: ChatCompletionRequest,
    response: Response,
    ctx: TurnContext,
    history: list[ModelMessage],
    *,
    project: Project,
    chat_id: str | None,
    title_chat: Callable[[str], Awaitable[None]] | None,
    pending: PendingTitle | None,
    client: ModelClient,
    model: str,
    lease: ModelLease,
    peer_id: str | None = None,
    turn_id: str | None = None,
    origin: ChatOrigin = "app",
) -> ChatCompletionResponse | StreamingResponse:
    """Run a routed turn, one at a time per ``(chat, turn id)``.

    A keyed turn on a recorded chat waits for any attempt still running under the
    same key, so a retry never runs beside the attempt it retries. An unkeyed turn,
    and any ``store: false`` turn, runs at once. See :func:`_run_routed_turn_once`
    for the arguments.

    Raises:
        StoreBusy: If the attempt running under the same key did not finish in time
            (``503 busy_retry``); nothing was written.
    """
    kwargs: dict[str, Any] = {
        "project": project,
        "chat_id": chat_id,
        "title_chat": title_chat,
        "pending": pending,
        "client": client,
        "model": model,
        "lease": lease,
        "peer_id": peer_id,
        "turn_id": turn_id,
        "origin": origin,
    }
    if turn_id is None or chat_id is None or request.store is False:
        return await _run_routed_turn_once(request, response, ctx, history, **kwargs)
    try:
        release = await _turn_gate.acquire((chat_id, turn_id), timeout=_TURN_GATE_WAIT_S)
    except TimeoutError as exc:
        raise StoreBusy(f"turn {turn_id} is still running on chat {chat_id}") from exc
    try:
        return await _run_routed_turn_once(
            request, response, ctx, history, release=release, **kwargs
        )
    except BaseException:
        release()
        raise


def _replay_events(
    reply: TurnReply,
) -> AsyncIterator[ActivityUpdate | AssistantTextDelta | TurnCompleted]:
    """Yield a stored reply as the agent events of a finished turn.

    The stored items come first, each once and settled, except ``served``, which the
    phone draws itself from the chunk's model field.

    Arguments:
        reply: The stored reply of the keyed turn.

    Returns:
        The replayed events.
    """

    async def events() -> AsyncIterator[ActivityUpdate | AssistantTextDelta | TurnCompleted]:
        for wire in reply.activity or []:
            if wire.get("kind") != "served":
                yield ActivityUpdate(item_from_wire(wire))
        yield AssistantTextDelta(reply.text)
        yield TurnCompleted(reply.finish_reason or "stop", Usage())  # type: ignore[arg-type]

    return events()


async def _run_routed_turn_once(
    request: ChatCompletionRequest,
    response: Response,
    ctx: TurnContext,
    history: list[ModelMessage],
    *,
    project: Project,
    chat_id: str | None,
    title_chat: Callable[[str], Awaitable[None]] | None,
    pending: PendingTitle | None,
    client: ModelClient,
    model: str,
    lease: ModelLease,
    peer_id: str | None = None,
    turn_id: str | None = None,
    origin: ChatOrigin = "app",
    release: Callable[[], None] | None = None,
) -> ChatCompletionResponse | StreamingResponse:
    """Run a turn whose project and chat are resolved. See :func:`_complete_on_model`.

    With a ``turn_id`` on a recorded chat the turn is idempotent (api.md 7.7): a
    stored assistant reply after the keyed user message is replayed with no model or
    tool call, and otherwise the model reruns, reusing the result of every tool call
    the turn already ran.

    Arguments:
        request: The chat completion request body.
        response: The response object, for the echoed id headers.
        ctx: The turn context.
        history: The request's messages as model messages.
        project: The resolved project.
        chat_id: The resolved chat id, or None for a stateless turn.
        title_chat: Titles the chat after the reply, or None when this turn does not.
        pending: The record of the chat's pending title, or None.
        client: The model client.
        model: The backend tag the turn runs on.
        lease: The turn's hold on ``model``.
        peer_id: The verified peer the sidecar stamped, or None.
        turn_id: The phone's id for this turn, bound for every tool call it makes
            (tools.md 3.2), or None for a fresh id per call.
        origin: Where the turn came from (api.md 7.8), which decides whether
            recording it promotes a hidden chat.
        release: Frees the turn's key in the gate once the response ends, or None
            for a turn that holds none. Calling it twice is harmless.

    Returns:
        The aggregated completion, or the streamed SSE response.
    """

    project_id = project.id
    record_chat_id = None if request.store is False else chat_id
    if turn_id is not None and record_chat_id is not None:
        replayed = store.get_turn_reply(record_chat_id, turn_id)
        if replayed is not None:
            return await _replay_turn(
                request,
                response,
                history,
                replayed,
                project_id=project_id,
                chat_id=chat_id,
                pending=pending,
                model=model,
                lease=lease,
                release=release,
            )
    ctx.project_id = project_id
    # None for a stateless turn: an audited tool invocation is then recorded as
    # chatless (tools.md section 7.1) rather than attributed to a chat id of "",
    # which no chat-scoped query and no chatless filter would ever match.
    ctx.chat_id = chat_id

    # Thread the owning project's settings into the turn so two projects never
    # leak instructions or tool policy into each other (issue #21). Tools, confirm
    # overrides, and the peer come from the layered policy rows (tools.md 4.2).
    ctx.project_instructions = project.instructions
    apply_turn_tools(
        ctx,
        store,
        project_id=project_id,
        chat_id=chat_id,
        peer_id=peer_id,
        web_search_configured=load_tools_config().searxng_url is not None,
        dispatch_enabled=_tool_dispatcher is not None,
        caps_lookup=_caps_report,
    )
    # Read before the user message is recorded below, which moves the chat's last
    # activity to now and would hide the gap that ends a notes session.
    ctx.project_notes = session_notes_block(project_id, chat_id, record=request.store is not False)

    # Recall the turn's relevant global memories so a Work fact never surfaces in a
    # Home chat: the scope pre-filter lives in the retriever's index (memory.md
    # section 2). They ride the latest user message's note, not the system message
    # (agent-loop.md 7.1). Off by default, so this is a no-op until a deployment
    # opts in.
    ctx.memories = await _recall_memories(ctx, project.memory_overrides)

    # Persist the incoming user turn before generation so a barge-in still records
    # what the user said (data-and-rest.md section 6). Symmetric across both
    # response forms, like the assistant write below. A store:false turn records
    # nothing even when it named an existing chat (api.md 7.5), so the write target
    # is None there while the echoed chat_id above still reports what resolved. The
    # recorded turn also counts on the chat, moving it up and maybe promoting it.
    _persist_user_message(record_chat_id, history, origin=origin, turn_id=turn_id)
    ledger = (
        _StoreToolLedger(record_chat_id, turn_id)
        if record_chat_id is not None and turn_id is not None
        else None
    )

    collector = ActivityCollector()
    if request.stream:
        events = run_agent_turn(
            ctx,
            client=client,
            model=model,
            dispatcher=_tool_dispatcher,
            audit=_audit_log,
            ledger=ledger,
        )
        include_usage = request.stream_options is not None and request.stream_options.include_usage
        body = sse_chat_stream(
            events,
            completion_id=f"chatcmpl-{uuid.uuid4().hex}",
            created=int(time.time()),
            model=model,
            include_usage=include_usage,
            on_complete=lambda text, reason, _usage: _persist_assistant_message(
                record_chat_id, text, reason, activity=_turn_activity(collector, model)
            ),
            collector=collector,
            on_capture=lambda text: _capture_proposals(
                ctx, text, project.memory_overrides, client=client, model=model
            ),
            after_reply=title_chat,
        )
        if turn_id is not None:
            # The body runs after this handler returns, so the scope is bound inside
            # it, around every step, not here (a `with` here would have exited).
            body = iterate_in_turn_scope(body, turn_id)
        headers = {
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
            "X-Sotto-Project-Id": project_id,
        }
        # A stateless turn resolved no chat, so there is no id to echo. Omitting the
        # header beats sending an empty one: a client that reads it back must not
        # mistake "" for a real chat and pin its cache to it (api.md 7.5).
        if chat_id is not None:
            headers["X-Sotto-Chat-Id"] = chat_id
        return _LeaseReleasingStreamingResponse(
            body,
            lease=lease,
            media_type="text/event-stream",
            headers=headers,
            on_close=_close_hook(pending, release),
        )

    # The lease covers the reply and the new chat's title after it, which runs on
    # the same model before the response returns (#396).
    try:
        with turn_scope(turn_id) if turn_id is not None else contextlib.nullcontext():
            turn = await run_agent_turn_buffered(
                ctx,
                client=client,
                model=model,
                dispatcher=_tool_dispatcher,
                audit=_audit_log,
                ledger=ledger,
                collector=collector,
                clock=_wall_clock,
            )
        # A backend that failed mid-turn yields finish_reason "error". Surface it as
        # a 502 rather than a 200 with empty content, and return before persisting
        # so a failed generation never pollutes the canonical store (api.md section
        # 9.1). The streaming path does the same in sse.py.
        if turn.finish_reason == "error":
            raise APIError(
                status_code=502,
                message="the model backend did not complete the turn",
                type_="upstream_error",
                param=None,
                code="model_backend_unavailable",
            )
        reply = turn.text
        # Persist symmetrically with the streamed path (api.md section 7): a
        # completed turn is saved under its resolved chat regardless of response
        # form, so a client that reuses the returned chat_id finds the reply in its
        # history.
        activity = _activity_wire(turn.activity, model, now=turn.ended_at)
        _persist_assistant_message(record_chat_id, reply, turn.finish_reason, activity=activity)
        if title_chat is not None:
            await title_chat(reply)
    finally:
        if pending is not None:
            pending.end()
        if release is not None:
            release()
        lease.release()

    return _buffered_completion(
        response,
        history,
        reply,
        finish_reason=turn.finish_reason,
        model=model,
        project_id=project_id,
        chat_id=chat_id,
        activity=activity,
    )


def _close_hook(
    pending: PendingTitle | None, release: Callable[[], None] | None
) -> Callable[[], None] | None:
    """Combine the end of a pending title and the release of a turn key into one hook."""
    if pending is None and release is None:
        return None

    def close() -> None:
        try:
            if pending is not None:
                pending.end()
        finally:
            if release is not None:
                release()

    return close


def _buffered_completion(
    response: Response,
    history: list[ModelMessage],
    reply: str,
    *,
    finish_reason: str,
    model: str,
    project_id: str,
    chat_id: str | None,
    activity: list[dict[str, object]] | None = None,
) -> ChatCompletionResponse:
    """Build the non-streamed completion body and set its echoed id headers.

    Arguments:
        response: The response object, for the echoed id headers.
        history: The request's messages as model messages.
        reply: The reply text.
        finish_reason: The turn's finish reason.
        model: The backend tag that served the turn.
        project_id: The resolved project id.
        chat_id: The resolved chat id, or None.
        activity: The turn's wire-shaped activity items, the served one last, or
            None or empty to omit ``sotto_activity``.

    Returns:
        The completion body.
    """
    prompt_tokens = sum(len((m.content or "").split()) for m in history)
    completion_tokens = len(reply.split())

    response.headers["X-Sotto-Project-Id"] = project_id
    if chat_id is not None:
        response.headers["X-Sotto-Chat-Id"] = chat_id
    return ChatCompletionResponse(
        model=model,
        project_id=project_id,
        chat_id=chat_id,
        sotto_activity=[ActivityItemOut(**wire) for wire in activity] if activity else None,  # type: ignore[arg-type]
        choices=[
            ChatCompletionChoice(
                index=0,
                message=ChatMessage(role="assistant", content=reply),
                finish_reason=finish_reason,  # type: ignore[arg-type]
            )
        ],
        usage=Usage(
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            total_tokens=prompt_tokens + completion_tokens,
        ),
    )


async def _replay_turn(
    request: ChatCompletionRequest,
    response: Response,
    history: list[ModelMessage],
    stored: TurnReply,
    *,
    project_id: str,
    chat_id: str | None,
    pending: PendingTitle | None,
    model: str,
    lease: ModelLease,
    release: Callable[[], None] | None,
) -> ChatCompletionResponse | StreamingResponse:
    """Answer a retried turn with the reply already stored for it (api.md 7.7).

    The wire shape is the one a fresh turn gives (same SSE chunks, or the same JSON
    body), but no model, tool or title call runs and nothing is stored or counted.

    Arguments:
        request: The chat completion request body.
        response: The response object, for the echoed id headers.
        history: The request's messages as model messages.
        stored: The stored reply: its text, finish reason (``stop`` when none was)
            and settled activity items.
        project_id: The resolved project id.
        chat_id: The resolved chat id.
        pending: The record of the chat's pending title, ended with the response.
        model: The backend tag, echoed on the chunks.
        lease: The turn's hold on ``model``, released with the response.
        release: Frees the turn's key in the gate, or None.

    Returns:
        The streamed or aggregated reply.
    """
    reply = stored.text
    finish_reason = stored.finish_reason or "stop"
    if request.stream:
        include_usage = request.stream_options is not None and request.stream_options.include_usage
        body = sse_chat_stream(
            _replay_events(stored),
            completion_id=f"chatcmpl-{uuid.uuid4().hex}",
            created=int(time.time()),
            model=model,
            include_usage=include_usage,
        )
        headers = {
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
            "X-Sotto-Project-Id": project_id,
        }
        if chat_id is not None:
            headers["X-Sotto-Chat-Id"] = chat_id
        return _LeaseReleasingStreamingResponse(
            body,
            lease=lease,
            media_type="text/event-stream",
            headers=headers,
            on_close=_close_hook(pending, release),
        )
    try:
        return _buffered_completion(
            response,
            history,
            reply,
            finish_reason=finish_reason,
            model=model,
            project_id=project_id,
            chat_id=chat_id,
            activity=stored.activity,
        )
    finally:
        if pending is not None:
            pending.end()
        if release is not None:
            release()
        lease.release()


def run() -> None:
    """Run the application with uvicorn.

    This is the entry point referenced by the ``sotto-orchestrator`` script in
    pyproject.toml. The bind host and port come from config
    (``SOTTO_ORCH_HOST`` / ``SOTTO_ORCH_PORT``), defaulting to loopback
    ``127.0.0.1:8000``. The native default never binds ``0.0.0.0``: the Mac
    exposes no public surface and the iroh sidecar is the only remote path in
    (config-and-secrets.md section 4.5). Containers opt into a public bind through
    the environment.
    """
    import uvicorn

    configure_logging()
    config = load_server_config()
    # access_log off: uvicorn's access line carries the query string (``prompt``, ``model``).
    uvicorn.run(
        "orchestrator.main:app",
        host=config.host,
        port=config.port,
        reload=False,
        access_log=False,
    )
