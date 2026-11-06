# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""REST handlers for the model-management surface (issue #226).

The app drives these to pick the single model every turn uses, keep it pinned
resident on the mini (fixing cold-load latency), and download new models with a
completion the app can notify on. This is Sotto's own management surface, distinct
from the OpenAI-compatible completion surface: ``GET /v1/models`` returns the Sotto
shape (``{models, active, recommended, evaluations_url, loaded}``, each model with
its verdict), not OpenAI's ``{"object": "list", ...}``.

The handlers depend only on the :class:`ModelManagementClient` port and the
:class:`~orchestrator.model_prefs.ModelPrefs` store, both resolved lazily from
:mod:`orchestrator.main` so this module does not import the app at load time and
so a test can swap either via ``app.dependency_overrides``. Errors use the api.md
OpenAI envelope: an unknown tag surfaces as ``404`` ``model_not_found``, and an
unreachable backend as ``502`` ``model_backend_unavailable``.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, Protocol

from fastapi import APIRouter, Depends
from fastapi.responses import StreamingResponse

from orchestrator.background_work import background_work
from orchestrator.errors import APIError
from orchestrator.eval.local_reports import load_local_report
from orchestrator.eval.packaged import PackagedComparison, model_evaluation, recommended_tag
from orchestrator.eval.verdict import EVALUATIONS_URL
from orchestrator.model.backends.ollama import (
    ModelBackendError,
    ModelNotResidentError,
    is_resident,
)
from orchestrator.model.tags import canonical_tag
from orchestrator.model_prefs import ModelPrefs
from orchestrator.model_usage import model_usage
from orchestrator.schemas import (
    ActiveModelRequest,
    ActiveModelResponse,
    LoadedModel,
    ModelEvaluation,
    ModelInfo,
    ModelPullRequest,
    ModelsList,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/v1/models", tags=["models"])

# newline-delimited JSON: one progress object per line, the shape a streaming
# HTTP client drains incrementally without an SSE framing layer.
_NDJSON_MEDIA_TYPE = "application/x-ndjson"


class ModelManagementClient(Protocol):
    """The native model-management port the handlers depend on (issue #226).

    The real :class:`~orchestrator.model.backends.ollama.OllamaModelClient`
    implements it over Ollama's native ``/api/*`` endpoints; tests inject a fake.
    Kept separate from :class:`~orchestrator.model.types.ModelClient` (stream and
    health) so the completion path never gains a dependency on model management.
    """

    async def list_models(self) -> list[dict[str, Any]]:
        """Return the installed models."""
        ...

    async def loaded_models(self) -> list[dict[str, Any]]:
        """Return the resident models."""
        ...

    async def pin(self, model: str) -> None:
        """Load a model and keep it resident."""
        ...

    async def unload(self, model: str) -> None:
        """Release a model from memory."""
        ...

    def pull(self, model: str) -> AsyncIterator[dict[str, Any]]:
        """Stream download progress for a model."""
        ...


def get_model_management_client() -> ModelManagementClient:
    """Provide the process-wide model-management client.

    Resolved lazily from :mod:`orchestrator.main` so this module does not import
    the app at load time and so a test overriding the dependency is honored.

    Returns:
        The active model-management client.
    """
    from orchestrator import main

    return main._model_client


def get_model_prefs() -> ModelPrefs:
    """Provide the process-wide model-preferences store.

    Resolved lazily from :mod:`orchestrator.main` so a test that swaps
    ``orchestrator.main.model_prefs`` (or overrides this dependency) is honored on
    the next request.

    Returns:
        The active :class:`~orchestrator.model_prefs.ModelPrefs`.
    """
    from orchestrator import main

    return main.model_prefs


def get_selected_model() -> str:
    """Provide the model every turn runs on, resolved on each call.

    Returns:
        The selected backend tag (see :func:`orchestrator.main.selected_model`).
    """
    from orchestrator import main

    return main.selected_model()


def get_selected_model_resolver() -> Callable[[], str]:
    """Provide a way to read the model in use at the moment it is needed.

    The switch handler reads the previous model only once it holds the switch
    lock, so it must resolve it then rather than when the request arrived.

    Returns:
        :func:`orchestrator.main.selected_model`.
    """
    from orchestrator import main

    return main.selected_model


def get_packaged_comparison() -> PackagedComparison | None:
    """Provide the packaged model comparison.

    Returns:
        The comparison loaded at startup, or None when there is none.
    """
    from orchestrator import main

    return main.packaged_comparison


def get_eval_reports_dir() -> Path:
    """Provide the directory of evaluation reports run on this Mac.

    Returns:
        The reports directory (see :func:`orchestrator.config.load_eval_reports_dir`).
    """
    from orchestrator.config import load_eval_reports_dir

    return load_eval_reports_dir()


type PromptAnchor = Callable[[Any, str], Awaitable[None]]


def get_prompt_anchor() -> PromptAnchor:
    """Provide what anchors the prompt cache after a switch pins a new model.

    Resolved lazily from :mod:`orchestrator.main`, which knows how a real turn's
    system message is built.

    Returns:
        :func:`orchestrator.main.anchor_prompt_cache`.
    """
    from orchestrator import main

    return main.anchor_prompt_cache


# A cold pin of the largest model Sotto runs (a 31B at Q4 read from disk into unified
# memory) takes tens of seconds; five minutes leaves wide headroom while still freeing the
# switch lock if the backend hangs, so one stuck pin cannot block every later switch. The
# cleanup after a saved switch can re-pin, a cold load too, so it gets the same bound, and
# the same bound caps how long the cleanup waits for the turns still on the old model.
_PIN_TIMEOUT_S = 300.0
_CLEANUP_TIMEOUT_S = 300.0
# Discarding a failed pin is one tags read and one unload, never a load.
_DISCARD_TIMEOUT_S = 30.0

# One switch at a time: two overlapping pins could each verify residency and then
# persist in either order, leaving the saved pick and the resident model apart.
# asyncio locks belong to the loop that first waits on them, so one is kept per loop.
_switch_locks: dict[asyncio.AbstractEventLoop, asyncio.Lock] = {}


# The deferred release of each replaced model still waiting for its turns to finish,
# by tag: at most one per tag, referenced until it ends so shutdown can cancel it.
_pending_releases: dict[str, asyncio.Task[None]] = {}

# The prompt-cache anchor in flight (from the startup pin, a switch, or an unlock),
# referenced until it ends so shutdown or the next anchor can cancel it. At most one
# runs at a time.
_pending_anchors: set[asyncio.Task[None]] = set()


type PinState = Literal["loading", "loaded", "failed"]
type PinFailureCode = Literal["timeout", "not_pulled", "not_resident", "unreachable", "error"]


@dataclass(frozen=True, slots=True)
class PinStatus:
    """Whether the model in use has been loaded resident, as ``/health/ready`` reports it.

    ``/health/ready`` is peer-exempt, so the status carries only fixed values: never
    an exception's text, which can name the backend URL or other internals. The full
    reason is logged where the pin fails.

    Arguments:
        model: The tag the status describes.
        state: ``loading`` while a pin of it is running, ``loaded`` once a pin of it
            succeeded, ``failed`` when one did not.
        code: Why the pin failed, for ``failed`` (see :func:`pin_failure_code`);
            otherwise None.
    """

    model: str
    state: PinState
    code: PinFailureCode | None = None


def pin_failure_code(error: BaseException) -> PinFailureCode:
    """Reduce a failed pin to the fixed code ``/health/ready`` may report.

    Arguments:
        error: What the pin raised.

    Returns:
        ``timeout`` for a pin past its bound, ``not_pulled`` for a tag the backend
        does not have, ``not_resident`` for a pin the backend accepted without
        keeping the model loaded, ``unreachable`` when the backend could not be
        reached, and ``error`` for anything else.
    """
    if isinstance(error, TimeoutError):
        return "timeout"
    if isinstance(error, ModelNotResidentError):
        return "not_resident"
    if isinstance(error, ModelBackendError):
        if error.status_code == 404:
            return "not_pulled"
        if error.status_code is None:
            return "unreachable"
    return "error"


# The latest pin of the model in use: the startup pin, then each saved switch. None
# until something has pinned (a client that cannot pin never does).
_pin_status: PinStatus | None = None


def pin_status() -> PinStatus | None:
    """Return the latest pin of the model in use.

    Returns:
        The status, or None when nothing has pinned a model yet.
    """
    return _pin_status


def record_pin(model: str, state: PinState, code: PinFailureCode | None = None) -> None:
    """Record a pin of ``model`` as the one ``/health/ready`` reports.

    Arguments:
        model: The tag being pinned.
        state: How the pin stands.
        code: Why it failed, for ``failed``.
    """
    global _pin_status
    _pin_status = PinStatus(model=model, state=state, code=code)


def finish_pin(model: str, state: PinState, code: PinFailureCode | None = None) -> None:
    """Record how a pin of ``model`` ended, unless a later pin has replaced it.

    A switch that saved another model while this pin ran owns the status now, so a
    late result for the old model must not overwrite it.

    Arguments:
        model: The tag the pin loaded.
        state: ``loaded`` or ``failed``.
        code: Why it failed, for ``failed``.
    """
    if _pin_status is not None and _pin_status.model == model:
        record_pin(model, state, code)


def _switch_lock() -> asyncio.Lock:
    """Return the lock that serializes model switches on the running loop.

    Returns:
        The switch lock for the current event loop.
    """
    loop = asyncio.get_running_loop()
    lock = _switch_locks.get(loop)
    if lock is None:
        _switch_locks.clear()
        lock = _switch_locks[loop] = asyncio.Lock()
    return lock


async def wait_for_pending_releases() -> None:
    """Wait until every deferred release scheduled so far has finished.

    Each release logs its own failures, so this never raises for one.
    """
    while _pending_releases:
        tasks = list(_pending_releases.values())
        await asyncio.gather(*tasks, return_exceptions=True)
        # As in wait_for_pending_anchors: an all-done gather does not yield, so the
        # finished releases are forgotten here rather than by their callbacks.
        for tag, task in list(_pending_releases.items()):
            if task in tasks:
                del _pending_releases[tag]


async def wait_for_pending_anchors() -> None:
    """Wait until every prompt-cache anchor started so far has finished.

    Each anchor logs its own failures, so this never raises for one.
    """
    while _pending_anchors:
        tasks = list(_pending_anchors)
        await asyncio.gather(*tasks, return_exceptions=True)
        # A gather over tasks that are all done completes without yielding to the
        # loop, so their done callbacks would never get to forget them: do it here.
        _pending_anchors.difference_update(tasks)


async def cancel_pending_anchors() -> None:
    """Cancel the prompt-cache anchors still running, for a clean shutdown."""
    tasks = list(_pending_anchors)
    for task in tasks:
        task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)


def schedule_anchor(model: str, client: ModelManagementClient, anchor: PromptAnchor) -> None:
    """Start anchoring the prompt cache on the model in use, in the background.

    Every anchor runs through here: the startup pin's, a switch's (called under the
    switch lock), and one a locked store put off until unlock. An anchor still running
    from earlier is cancelled, since its model is no longer the one just pinned. The
    new anchor holds ``model``'s lease from this call until it ends, so a switch away
    meanwhile defers the unload until it ends; shutdown cancels it. It is also a live
    turn for that long (:mod:`orchestrator.background_work`), so no background job
    runs beside it; the mark ends with the lease.

    Arguments:
        model: The model just pinned.
        client: The model client that pinned it.
        anchor: Sends the anchor; it logs and swallows its own failures, and bounds
            its own time.
    """
    for earlier in list(_pending_anchors):
        earlier.cancel()
    background_work.turn_started()
    lease = model_usage.acquire(model, on_release=background_work.turn_finished)

    async def run() -> None:
        try:
            await anchor(client, model)
        finally:
            lease.release()

    task = asyncio.create_task(run())
    _pending_anchors.add(task)

    def _forget(done: asyncio.Task[None]) -> None:
        # A task cancelled before it ever ran never reaches its finally.
        lease.release()
        _pending_anchors.discard(done)

    task.add_done_callback(_forget)


async def cancel_pending_releases() -> None:
    """Cancel the deferred releases still waiting, for a clean shutdown."""
    tasks = list(_pending_releases.values())
    for task in tasks:
        task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)


def _cancel_release(tag: str) -> None:
    """Cancel the deferred release of ``tag``, if one is waiting.

    Only called under the switch lock, so the release cannot be mid-unload: it is
    either waiting for the tag's turns to finish or waiting for the lock.

    Arguments:
        tag: The canonical tag whose release is no longer wanted.
    """
    task = _pending_releases.pop(tag, None)
    if task is not None:
        task.cancel()


def _backend_error(exc: ModelBackendError) -> APIError:
    """Translate a backend failure into the OpenAI error envelope.

    A ``404`` from the backend (an unknown tag) maps to ``404`` ``model_not_found``
    (api.md section 9); anything else (backend down, 5xx) maps to ``502``
    ``model_backend_unavailable``.

    Arguments:
        exc: The backend error raised by the management client.

    Returns:
        The APIError to raise so the handler returns the right status and code.
    """
    if exc.status_code == 404:
        return APIError(
            status_code=404,
            message=str(exc),
            type_="not_found",
            code="model_not_found",
        )
    return APIError(
        status_code=502,
        message=str(exc),
        type_="upstream_error",
        code="model_backend_unavailable",
    )


def _evaluation_for(
    name: str, comparison: PackagedComparison | None, reports_dir: Path
) -> ModelEvaluation | None:
    """Work out one installed model's verdict without ever failing the listing.

    A bad local report file must not take the whole picker down, so any failure
    falls back to the packaged verdict, or to null (not evaluated).

    Arguments:
        name: The installed model's tag.
        comparison: The packaged model comparison, or None when there is none.
        reports_dir: The directory of evaluation reports run on this Mac.

    Returns:
        The model's evaluation, or None when it has none.
    """
    try:
        verdict = model_evaluation(name, comparison, load_local_report(name, reports_dir))
    except Exception:
        logger.warning("could not evaluate %s from its local report", name, exc_info=True)
        try:
            verdict = model_evaluation(name, comparison, None)
        except Exception:
            logger.warning("could not read the packaged verdict for %s", name, exc_info=True)
            return None
    if verdict is None:
        return None
    return ModelEvaluation(verdict=verdict.code, summary=verdict.summary)


def can_chat(entry: dict[str, Any]) -> bool:
    """Return whether an installed model can hold a conversation.

    Ollama lists each tag's capabilities. A tag without ``completion`` (an embedding
    model such as the memory embedder) cannot answer a turn, so it is neither listed
    as a model to talk to nor accepted as the model in use. A tag whose capabilities
    are unknown (an engine too old to report them) is given the benefit of the doubt.

    Arguments:
        entry: One installed model as the management client lists it.

    Returns:
        False only when the backend reported capabilities and ``completion`` is not
        among them.
    """
    capabilities = entry.get("capabilities")
    return capabilities is None or "completion" in capabilities


def _model_infos(
    installed: list[dict[str, Any]], comparison: PackagedComparison | None, reports_dir: Path
) -> list[ModelInfo]:
    """Build the listing's entries, each with its verdict.

    Arguments:
        installed: The backend's installed models.
        comparison: The packaged model comparison, or None when there is none.
        reports_dir: The directory of evaluation reports run on this Mac.

    Returns:
        One entry per installed model that can chat (see :func:`can_chat`), in the
        backend's order.
    """
    return [
        ModelInfo(
            name=entry["name"],
            size=entry.get("size"),
            modified_at=entry.get("modified_at"),
            evaluation=_evaluation_for(entry["name"], comparison, reports_dir),
        )
        for entry in installed
        if can_chat(entry)
    ]


@router.get("", response_model=ModelsList)
async def list_models(
    client: ModelManagementClient = Depends(get_model_management_client),
    selected: str = Depends(get_selected_model),
    comparison: PackagedComparison | None = Depends(get_packaged_comparison),
    reports_dir: Path = Depends(get_eval_reports_dir),
) -> ModelsList:
    """List installed models with their verdicts, the model in use, and the resident set.

    Only models that can chat are listed (an embedding model is not one). Each
    installed model carries the verdict from its newest complete local run, else
    the packaged comparison's, else null (not evaluated).

    Arguments:
        client: The model-management client.
        selected: The model every turn runs on.
        comparison: The packaged model comparison, or None when there is none.
        reports_dir: The directory of evaluation reports run on this Mac.

    Returns:
        The Sotto ``{models, active, recommended, evaluations_url, loaded}`` listing.

    Raises:
        APIError: ``502`` when the backend is unreachable.
    """
    try:
        # The installed set and the resident set are independent backend calls, so
        # overlap them rather than paying both latencies in series.
        installed, loaded = await asyncio.gather(client.list_models(), client.loaded_models())
    except ModelBackendError as exc:
        raise _backend_error(exc) from exc
    # Each verdict may read and parse a saved report from disk, so the whole list is
    # built off the event loop rather than blocking every other request meanwhile.
    models = await asyncio.to_thread(_model_infos, installed, comparison, reports_dir)
    return ModelsList(
        models=models,
        active=selected,
        recommended=recommended_tag(comparison),
        evaluations_url=EVALUATIONS_URL,
        loaded=[
            LoadedModel(
                name=entry["name"],
                size_vram=entry.get("size_vram"),
                expires_at=entry.get("expires_at"),
            )
            for entry in loaded
        ],
    )


@router.post("/active", response_model=ActiveModelResponse)
async def set_active_model(
    body: ActiveModelRequest,
    client: ModelManagementClient = Depends(get_model_management_client),
    prefs: ModelPrefs = Depends(get_model_prefs),
    selected: Callable[[], str] = Depends(get_selected_model_resolver),
    anchor: PromptAnchor = Depends(get_prompt_anchor),
) -> ActiveModelResponse:
    """Pin the model every turn uses, loading it resident, then release the old one.

    The pin happens first: a bad tag fails here before the preference is persisted,
    so a failed switch never leaves a broken active model. A missing, null or empty
    model fails request validation (``422``) and changes nothing. A bare name is
    stored as ``name:latest``, the spelling Ollama lists. Switches run one at a
    time. Once the new model is resident and saved, the switch answers, and the
    previous model is unloaded in the background as soon as the turns still running
    on it finish (see :func:`_release_when_idle`), so the two are not both held in
    memory (unless both tags name the same weights). The pin is bounded by
    ``_PIN_TIMEOUT_S``, so a hung backend fails it rather than holding the lock, and a
    failed pin is unloaded again on a best-effort basis. Once the pick is saved, the
    cleanup never turns the switch into a failure; it only ever logs. Once the pick is
    saved the prompt cache is also anchored on the new model in the background
    (docs/specs/agent-loop.md section 7.3), best-effort, holding its lease.

    Arguments:
        body: The requested model.
        client: The model-management client.
        prefs: The persisted model preferences.
        selected: Reads the model in use before this switch.
        anchor: Anchors the prompt cache on the new model.

    Returns:
        The model now in use.

    Raises:
        APIError: ``400 model_not_chat_capable`` for an installed model that cannot
            chat (an embedding model), ``404`` for an unknown tag, ``502`` when the
            backend is unreachable, cannot keep the model resident, or does not answer
            in time, and ``500 model_prefs_unwritable`` when the pick cannot be saved (the new
            model is then released again and the model in use does not change).
    """
    model = canonical_tag(body.model)
    # Refused before the switch marks itself live, so a request that changes nothing
    # never stops a running background job.
    await _refuse_if_cannot_chat(model, client)
    # A switch is live for its whole run, like a turn: background model work stops (a
    # running job is cancelled and queued again, to rerun on the new model) and does
    # not start until the switch and the anchor it schedules are done.
    async with background_work.live_turn():
        return await _switch_to(model, client, prefs, selected, anchor)


async def _switch_to(
    model: str,
    client: ModelManagementClient,
    prefs: ModelPrefs,
    selected: Callable[[], str],
    anchor: PromptAnchor,
) -> ActiveModelResponse:
    """Run one switch for :func:`set_active_model`, which documents it.

    Arguments:
        model: The canonical tag requested, already checked as able to chat.
        client: The model-management client.
        prefs: The persisted model preferences.
        selected: Reads the model in use before this switch.
        anchor: Anchors the prompt cache on the new model.

    Returns:
        The model now in use.
    """
    async with _switch_lock():
        previous = selected()
        await _pin_or_discard(model, previous, client)
        try:
            prefs.set_active(model)
        except OSError as exc:
            # The pick was not saved, so the model in use is still `previous`: release
            # the one just pinned rather than leave both resident.
            await _discard_failed_pin(model, previous, client)
            raise APIError(
                status_code=500,
                message=f"could not save the switch to '{model}': {exc}",
                type_="server_error",
                code="model_prefs_unwritable",
            ) from exc
        record_pin(model, "loaded")
        # The switch is done once the pick is saved. Turns that read `previous` before
        # the save may still be running on it, so its unload waits for them in the
        # background rather than here.
        _schedule_release(previous, model, client, selected)
        schedule_anchor(model, client, anchor)
        if model != previous:
            await _requeue_old_model_warms()
    return ActiveModelResponse(active=model)


async def _requeue_old_model_warms() -> None:
    """Queue the chat warms waiting under the old model's keys again, best-effort.

    Their keys name the prompts rendered for the model a saved switch replaced, and
    the new model has none of them cached, so each is queued again under the key of
    the prompt it now sends (agent-loop.md 7.5). Runs after the switch marked itself
    live, so a warm the switch preempted (put back at the front of the queue) is
    queued again too. Nothing it queues runs before the switch and its anchor end.
    """
    from orchestrator import main

    try:
        requeued = await main.requeue_warms_for_switch()
    except Exception:
        logger.warning("could not queue the waiting prompt warms for the new model", exc_info=True)
        return
    if requeued:
        logger.info("queued %d prompt warm(s) again for the new model", len(requeued))


async def _refuse_if_cannot_chat(model: str, client: ModelManagementClient) -> None:
    """Refuse a switch to an installed model that cannot answer a turn.

    Checked before the pin, so an embedding model is never loaded as the model in
    use. A tag that is not installed passes through to the pin, which reports it
    unknown.

    Arguments:
        model: The canonical tag requested.
        client: The model-management client.

    Raises:
        APIError: ``400 model_not_chat_capable`` when the backend lists the tag
            without the ``completion`` capability, ``502`` when the backend is
            unreachable.
    """
    try:
        installed = await client.list_models()
    except ModelBackendError as exc:
        raise _backend_error(exc) from exc
    for entry in installed:
        if canonical_tag(entry["name"]) == model and not can_chat(entry):
            raise APIError(
                status_code=400,
                message=f"'{model}' cannot hold a conversation (it is not a chat model)",
                type_="invalid_request_error",
                code="model_not_chat_capable",
            )


def _schedule_release(
    previous: str, model: str, client: ModelManagementClient, selected: Callable[[], str]
) -> None:
    """Start the background release of ``previous`` after a saved switch to ``model``.

    Called under the switch lock. ``model`` is in use again, so a release of it still
    waiting from an earlier switch is cancelled. A release of ``previous`` still
    waiting is replaced by this one, which gets a fresh wait.

    Arguments:
        previous: The model in use before the switch.
        model: The model the switch saved.
        client: The model-management client.
        selected: Reads the model in use when the release finally runs.
    """
    _cancel_release(model)
    if previous == model:
        return
    _cancel_release(previous)
    task = asyncio.create_task(_release_when_idle(previous, client, selected))
    _pending_releases[previous] = task

    def _forget(done: asyncio.Task[None]) -> None:
        if _pending_releases.get(previous) is done:
            del _pending_releases[previous]

    task.add_done_callback(_forget)


async def _release_when_idle(
    previous: str, client: ModelManagementClient, selected: Callable[[], str]
) -> None:
    """Unload ``previous`` once the turns still using it finish.

    The wait is bounded by ``_CLEANUP_TIMEOUT_S``. On a timeout the model is unloaded
    anyway and the late turns are logged as they end, since one may load it again.
    The unload itself takes the switch lock and re-checks under it, so a later switch
    cannot race it: nothing is unloaded when ``previous`` is the model in use again (a
    switch back), and when a new turn took a hold between the wait ending and the
    lock, the wait resumes within the same bound. Every failure is logged; the switch
    it follows has already succeeded.

    Arguments:
        previous: The model to release.
        client: The model-management client.
        selected: Reads the model in use at the moment of the unload.
    """
    loop = asyncio.get_running_loop()
    deadline = loop.time() + _CLEANUP_TIMEOUT_S
    try:
        while True:
            idle = await model_usage.wait_idle(previous, max(deadline - loop.time(), 0.0))
            async with _switch_lock():
                current = selected()
                if current == previous:
                    return
                if idle and model_usage.in_use(previous):
                    continue
                if not idle:
                    logger.warning(
                        "%s is still in use by %d turn(s) after %g s; unloading it anyway, "
                        "and a turn that sends it another request will load it again",
                        previous,
                        model_usage.in_use(previous),
                        _CLEANUP_TIMEOUT_S,
                    )
                    model_usage.note_unloaded_while_in_use(previous)
                async with asyncio.timeout(_CLEANUP_TIMEOUT_S):
                    await _release_previous(current, previous, client)
                return
    except Exception:
        logger.warning("releasing %s after a switch did not finish", previous, exc_info=True)


async def _pin_or_discard(model: str, previous: str, client: ModelManagementClient) -> None:
    """Pin ``model`` within ``_PIN_TIMEOUT_S``, discarding it if the pin fails.

    A pin that timed out or failed its residency check can still finish loading in
    the backend with ``keep_alive: -1``, which would leave a stray model resident. So a
    failed pin is followed by a best-effort unload of ``model``, skipped when it is the
    model in use or shares its weights, and skipped for an unknown tag (``404``), which
    has nothing to load.

    Arguments:
        model: The canonical tag to pin.
        previous: The model in use before this switch.
        client: The model-management client.

    Raises:
        APIError: ``404`` for an unknown tag, ``502`` when the backend is
            unreachable, cannot hold the model resident, or does not answer in time.
    """
    try:
        async with asyncio.timeout(_PIN_TIMEOUT_S):
            await client.pin(model)
    except TimeoutError as exc:
        await _discard_failed_pin(model, previous, client)
        raise APIError(
            status_code=502,
            message=(
                f"switching to '{model}' did not finish within {_PIN_TIMEOUT_S:g} s; "
                "the model backend is not responding"
            ),
            type_="upstream_error",
            code="model_backend_unavailable",
        ) from exc
    except ModelBackendError as exc:
        if exc.status_code != 404:
            await _discard_failed_pin(model, previous, client)
        raise _backend_error(exc) from exc


async def _discard_failed_pin(model: str, previous: str, client: ModelManagementClient) -> None:
    """Best-effort unload of a tag whose pin failed, sparing the model in use.

    Arguments:
        model: The tag whose pin failed.
        previous: The model in use, which must stay loaded.
        client: The model-management client.
    """
    if model == previous:
        return
    try:
        async with asyncio.timeout(_DISCARD_TIMEOUT_S):
            if _shares_weights(model, previous, await _installed_digests(client)):
                return
            await client.unload(model)
    except Exception:
        logger.warning("could not unload %s after its pin failed", model, exc_info=True)


async def _release_previous(model: str, previous: str, client: ModelManagementClient) -> None:
    """Unload ``previous``, keeping ``model``, the model now in use, resident.

    Ollama keys a loaded model by its weights, not its name, so unloading an alias of
    the same weights would unload the model just pinned. The unload is skipped when
    the two tags share a digest, and if the new model is gone from the resident set
    afterwards anyway it is pinned again.

    Arguments:
        model: The canonical tag now in use.
        previous: The model in use before this switch.
        client: The model-management client.

    Raises:
        ModelBackendError: When the unload, the residency read or the re-pin fails.
            The caller logs it; the switch has already succeeded.
    """
    if previous == model:
        return
    digests = await _installed_digests(client)
    if _shares_weights(model, previous, digests):
        return
    await client.unload(previous)
    if is_resident(model, await client.loaded_models(), digests.get(model)):
        return
    logger.warning("unloading %s also unloaded %s; pinning it again", previous, model)
    await client.pin(model)


def _shares_weights(model: str, other: str, digests: dict[str, str]) -> bool:
    """Whether two canonical tags name the same weights, by their known digests.

    Arguments:
        model: A canonical tag.
        other: Another canonical tag.
        digests: The installed tags' digests (see :func:`_installed_digests`).

    Returns:
        True only when both digests are known and equal.
    """
    digest = digests.get(model)
    return digest is not None and digest == digests.get(other)


async def _installed_digests(client: ModelManagementClient) -> dict[str, str]:
    """Map each installed tag, spelled canonically, to its known weights digest.

    Arguments:
        client: The model-management client.

    Returns:
        The tags whose digest is known. Empty when the listing cannot be read, so
        every digest reads as unknown.
    """
    try:
        installed = await client.list_models()
    except ModelBackendError:
        logger.warning("could not read the installed models to compare digests")
        return {}
    return {
        canonical_tag(str(entry["name"])): entry["digest"]
        for entry in installed
        if entry.get("digest")
    }


@router.post("/pull")
async def pull_model(
    body: ModelPullRequest,
    client: ModelManagementClient = Depends(get_model_management_client),
) -> StreamingResponse:
    """Download a model, streaming newline-delimited progress (issue #226).

    Each line is one backend progress object (``status`` and, while transferring,
    ``total`` / ``completed``); the app renders a progress row and notifies on the
    terminal line. A backend failure is delivered as a terminal
    ``{"status": "error", ...}`` line rather than an HTTP error, so a client
    draining the stream always sees a clean end.

    Arguments:
        body: The tag to pull.
        client: The model-management client.

    Returns:
        A streaming newline-delimited-JSON response of pull progress.
    """

    async def progress() -> AsyncIterator[bytes]:
        async for event in client.pull(body.model):
            yield (json.dumps(event) + "\n").encode()

    return StreamingResponse(progress(), media_type=_NDJSON_MEDIA_TYPE)
