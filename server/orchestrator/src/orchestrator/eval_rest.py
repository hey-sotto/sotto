# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""The POST /v1/eval/run streaming endpoint (#379).

Runs the model-fitness suite against the configured backend and streams the
result as NDJSON: one ``{"type": "progress", ...}`` line per completed cell,
then a terminal ``{"type": "report", "report": {...}}`` line carrying the full
EvalReport. It is a ``/v1`` route, so the app's ``enforce_peer_header`` backstop
applies to it exactly as it does to the completion surface.

A module-level guard rejects a second concurrent run with 409
``eval_in_progress``: the suite saturates the model engine, so two at once would
only thrash it and skew every latency measurement.
"""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import json
import logging
import os
from collections.abc import AsyncIterator
from datetime import UTC, datetime

from fastapi import APIRouter
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from .config import DEFAULT_OLLAMA_HOST, load_eval_reports_dir
from .errors import APIError
from .eval import SUITE_VERSION
from .eval.dimensions import DIMENSIONS, LOOP_DIMENSIONS
from .eval.judge import ModelJudge, SelfPreferenceError, assert_judge_distinct
from .eval.local_reports import save_local_report
from .eval.packaged import PackagedComparison, report_verdict
from .eval.runner import run_suite
from .eval.surfaces import NativeChatSurface
from .eval.types import CellKey, EvalReport
from .model.backends.ollama import OllamaModelClient
from .model.router import ModelRouter

logger = logging.getLogger(__name__)

router = APIRouter()

# The full model-scored dimension matrix, run when the request names none, derived
# from the DIMENSIONS registry so a dimension added there needs no separate edit
# here. Sorted for stable, reproducible output. The memory host-behavior dimension
# is excluded (it has no per-turn model scorer).
DEFAULT_DIMENSIONS = tuple(sorted(DIMENSIONS))

# Guards against a second concurrent run thrashing the model engine (#379). The guard is
# the running worker task itself, not a bool: a request is rejected only while a task is
# in flight (`not done()`). Tracking the task rather than a flag makes the guard
# self-healing. A bool set in the handler and cleared in the stream generator's `finally`
# leaks permanently if the response is dropped before the generator's first iteration
# (that `finally` never runs), whereas a finished-or-cancelled task always reports
# `done()`, so a stale reference can never wedge the endpoint.
_eval_task: asyncio.Task[None] | None = None

# Sentinel the worker enqueues to signal end-of-stream to the draining generator.
_DONE = object()


class EvalRunRequest(BaseModel):
    """The POST /v1/eval/run request body.

    Arguments:
        model: The backend model tag to evaluate.
        think: Think postures to run.
        samples: Draws per cell.
        temperature: Sampling temperature. Defaults to 0.7, matching production; the
            N draws per cell are meaningful only at a nonzero temperature (at 0 the
            backend is greedy and every draw is identical).
        seed: Base sampling seed.
        dimensions: Dimension ids to evaluate; defaults to the full matrix.
        host_label: Host label recorded on the report.
        judge_model: Optional backend tag to grade judge-scored tasks with (must
            differ from ``model``). When None, judge-scored tasks are skipped.
    """

    model: str
    think: list[str] = Field(default_factory=lambda: ["off"])
    samples: int = Field(default=8, gt=0)
    temperature: float = 0.7
    seed: int = 7
    dimensions: list[str] = Field(default_factory=lambda: list(DEFAULT_DIMENSIONS))
    host_label: str = "local"
    judge_model: str | None = None


def surface_for_request(body: EvalRunRequest, think: str) -> NativeChatSurface:
    """Build the model surface a request runs one think mode's cells against.

    A module-level function so tests can monkeypatch it with a scripted surface,
    running the endpoint end to end with no live model.

    Arguments:
        body: The parsed request body (unused today; the backend is configured
            process-wide, but it is threaded through for future per-request hosts).
        think: The think posture the surface serves.

    Returns:
        A NativeChatSurface bound to the configured Ollama-compatible backend.
    """
    base_url = os.environ.get("OLLAMA_HOST", DEFAULT_OLLAMA_HOST)
    return NativeChatSurface(base_url)


def get_packaged_comparison() -> PackagedComparison | None:
    """Provide the packaged model comparison a run's verdict is computed against.

    Resolved lazily from :mod:`orchestrator.main`, like ``get_model_prefs``, so a
    test that swaps ``orchestrator.main.packaged_comparison`` is honored on the
    next run.

    Returns:
        The packaged comparison, or None when there is none.
    """
    from orchestrator import main

    return main.packaged_comparison


def _progress_line(event: dict) -> str:
    """Serialize one run_suite progress event to an NDJSON line.

    Arguments:
        event: The progress event dict, whose ``cell`` is a CellKey.

    Returns:
        A single JSON line (newline-terminated).
    """
    cell: CellKey = event["cell"]
    payload = {
        "type": "progress",
        "cell": dataclasses.asdict(cell),
        "rate": event["rate"],
        "done": event["done"],
        "total": event["total"],
    }
    return json.dumps(payload) + "\n"


def _report_line(report: EvalReport) -> str:
    """Serialize the terminal report to an NDJSON line.

    Arguments:
        report: The finished, stamped EvalReport.

    Returns:
        A single JSON line (newline-terminated).
    """
    return json.dumps({"type": "report", "report": dataclasses.asdict(report)}) + "\n"


async def _run_suite_worker(body: EvalRunRequest, queue: asyncio.Queue) -> None:
    """Run the suite to completion, feeding results onto ``queue`` for the streamer.

    Owns the whole run so the concurrency guard can track it as a task: it builds
    and closes the loop-dimension model client, runs the suite, stamps the report,
    and always enqueues the ``_DONE`` sentinel last. A finished, failed, or
    cancelled worker reports ``done()``, which is what makes the guard self-healing.

    Arguments:
        body: The parsed request body.
        queue: The bridge the draining generator reads results from.
    """
    # Clients are declared here but BUILT inside the try, so any failure while
    # building or running still closes them and enqueues _DONE. Building them before
    # the try risks leaking a client and, worse, hanging the drain forever when the
    # sentinel is never enqueued. The judge/model self-preference pairing is validated
    # in the handler before this task is even created, so it cannot fail here.
    owned_client: OllamaModelClient | None = None
    loop_router: ModelRouter | None = None
    judge: ModelJudge | None = None
    owned_judge_client: OllamaModelClient | None = None
    try:
        # A loop dimension (multi_step) runs through the real agent loop, so it needs a
        # model client and a model-pinned router, built only when one is requested.
        if any(d in LOOP_DIMENSIONS for d in body.dimensions):
            owned_client = OllamaModelClient(os.environ.get("OLLAMA_HOST", DEFAULT_OLLAMA_HOST))
            loop_router = ModelRouter({"fast": body.model, "quality": body.model})
            loop_router.set_active(body.model)
        # A judge-scored task grades through a separate judge model on its own client.
        if body.judge_model:
            owned_judge_client = OllamaModelClient(
                os.environ.get("OLLAMA_HOST", DEFAULT_OLLAMA_HOST)
            )
            judge = ModelJudge(owned_judge_client, body.judge_model)

        report = await run_suite(
            model=body.model,
            think_modes=body.think,
            samples=body.samples,
            dimensions=body.dimensions,
            suite_version=SUITE_VERSION,
            surface_for=lambda think: surface_for_request(body, think),
            client_for=(None if owned_client is None else (lambda _task: owned_client)),
            router=loop_router,
            on_progress=queue.put_nowait,
            host_label=body.host_label,
            temperature=body.temperature,
            seed=body.seed,
            judge=judge,
        )
        report.generated_at = datetime.now(UTC).isoformat()
        report.verdict = report_verdict(report, get_packaged_comparison())
        # Keep a complete run so the models list can show this Mac's own verdict.
        # A failed write is logged inside and must not lose the report.
        save_local_report(report, load_eval_reports_dir())
        await queue.put(("report", report))
    except Exception as exc:  # surface a failed run as a terminal error line
        logger.exception("eval run failed")
        await queue.put(("error", exc))
    finally:
        if owned_client is not None:
            await owned_client.aclose()
        if owned_judge_client is not None:
            await owned_judge_client.aclose()
        await queue.put(_DONE)


async def _drain(queue: asyncio.Queue, task: asyncio.Task[None]) -> AsyncIterator[str]:
    """Drain the worker's queue into NDJSON lines, cancelling the worker on teardown.

    The suite reports progress through a synchronous callback bridged onto the queue,
    so lines stream live rather than buffering the whole run. If the client
    disconnects mid-stream, this generator's ``finally`` cancels the worker rather
    than letting an orphaned run thrash the model engine for a reader who is gone.

    Arguments:
        queue: The queue the worker feeds.
        task: The worker task, so it can be cancelled when the stream is torn down.

    Yields:
        NDJSON lines: one progress line per cell, then one terminal report line.
    """
    try:
        while True:
            item = await queue.get()
            if item is _DONE:
                break
            if isinstance(item, tuple) and item[0] == "report":
                yield _report_line(item[1])
            elif isinstance(item, tuple) and item[0] == "error":
                yield json.dumps({"type": "error", "message": str(item[1])}) + "\n"
            else:
                yield _progress_line(item)
    finally:
        # A finished task is a no-op to cancel; an abandoned one (the client went away
        # before the loop above drained _DONE) stops promptly instead of running the
        # suite to completion for no reader.
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task


@router.post("/v1/eval/run")
async def run_eval(body: EvalRunRequest) -> StreamingResponse:
    """Run the model-fitness suite and stream the result as NDJSON (#379).

    The worker task is created here and tracked as the concurrency guard. Because
    the check ("is a task still running?") and the assignment happen with no await
    between them, two requests cannot both pass; and because the guard is the task's
    own ``done()`` state, it can never wedge: a worker that finished, failed, or was
    cancelled clears the way for the next run even if the stream was never drained.

    Arguments:
        body: The evaluation run request.

    Returns:
        A streaming NDJSON response of per-cell progress then the final report.

    Raises:
        APIError: 409 ``eval_in_progress`` when a run is already underway, or 400
            ``judge_self_preference`` when the judge model is the model under test.
    """
    global _eval_task
    if _eval_task is not None and not _eval_task.done():
        raise APIError(
            status_code=409,
            message="an evaluation run is already in progress; retry when it finishes",
            type_="invalid_request_error",
            param=None,
            code="eval_in_progress",
        )
    # Validate the judge/model pairing here, before the worker task exists, so a bad
    # pairing is a clean 400 rather than a stream that hangs (the worker would raise
    # before enqueueing its end sentinel). The worker then builds the judge trusting
    # the pairing is valid.
    if body.judge_model:
        try:
            assert_judge_distinct(judge_model=body.judge_model, model_under_test=body.model)
        except SelfPreferenceError as exc:
            raise APIError(
                status_code=400,
                message=str(exc),
                type_="invalid_request_error",
                param="judge_model",
                code="judge_self_preference",
            ) from exc
    queue: asyncio.Queue = asyncio.Queue()
    # create_task schedules but does not await, so the check above and this assignment
    # are atomic in the event loop: no second request can slip in between them.
    _eval_task = asyncio.create_task(_run_suite_worker(body, queue))
    return StreamingResponse(_drain(queue, _eval_task), media_type="application/x-ndjson")
