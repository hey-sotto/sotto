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

from .config import DEFAULT_OLLAMA_HOST
from .errors import APIError
from .eval import SUITE_VERSION
from .eval.dimensions import DIMENSIONS, LOOP_DIMENSIONS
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

# Guards against a second concurrent run thrashing the model engine (#379).
_eval_in_progress = False


class EvalRunRequest(BaseModel):
    """The POST /v1/eval/run request body.

    Arguments:
        model: The backend model tag to evaluate.
        tiers: Tier labels to run.
        think: Think postures to run.
        samples: Draws per cell.
        temperature: Sampling temperature.
        seed: Base sampling seed.
        dimensions: Dimension ids to evaluate; defaults to the full matrix.
        host_label: Host label recorded on the report.
    """

    model: str
    tiers: list[str] = Field(default_factory=lambda: ["fast", "quality"])
    think: list[str] = Field(default_factory=lambda: ["off"])
    samples: int = Field(default=8, gt=0)
    temperature: float = 0.0
    seed: int = 7
    dimensions: list[str] = Field(default_factory=lambda: list(DEFAULT_DIMENSIONS))
    host_label: str = "local"


def surface_for_request(body: EvalRunRequest, tier: str, think: str) -> NativeChatSurface:
    """Build the model surface a request runs one (tier, think) cell group against.

    A module-level function so tests can monkeypatch it with a scripted surface,
    running the endpoint end to end with no live model.

    Arguments:
        body: The parsed request body (unused today; the backend is configured
            process-wide, but it is threaded through for future per-request hosts).
        tier: The tier the surface serves.
        think: The think posture the surface serves.

    Returns:
        A NativeChatSurface bound to the configured Ollama-compatible backend.
    """
    base_url = os.environ.get("OLLAMA_HOST", DEFAULT_OLLAMA_HOST)
    return NativeChatSurface(base_url)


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


async def _run_and_stream(body: EvalRunRequest) -> AsyncIterator[str]:
    """Run the suite and yield its NDJSON progress and report lines.

    The suite reports progress through a synchronous callback, so cells are
    bridged onto an asyncio queue that this generator drains as they complete,
    keeping the stream live rather than buffering the whole run. The report is
    stamped with the wall clock here at the boundary (run_suite leaves it empty).

    If the client disconnects mid-stream, the generator is torn down and this
    function's ``finally`` runs with the worker still in flight. The worker is
    cancelled there rather than awaited to completion: the suite saturates the
    model engine, so letting an orphaned run finish for a reader who is gone would
    hold the concurrency guard and thrash the engine for output nobody reads.

    Arguments:
        body: The parsed request body.

    Yields:
        NDJSON lines: one progress line per cell, then one terminal report line.
    """
    global _eval_in_progress
    queue: asyncio.Queue = asyncio.Queue()
    _DONE = object()

    # A loop dimension (multi_step) runs through the real agent loop, so it needs a
    # model client and a model-pinned router. Build one shared client per run only when
    # such a dimension is requested, and close it when the run ends. Single-turn-only
    # runs never build it.
    owned_client: OllamaModelClient | None = None
    loop_router: ModelRouter | None = None
    if any(d in LOOP_DIMENSIONS for d in body.dimensions):
        owned_client = OllamaModelClient(os.environ.get("OLLAMA_HOST", DEFAULT_OLLAMA_HOST))
        loop_router = ModelRouter({"fast": body.model, "quality": body.model})
        loop_router.set_active(body.model)

    async def _worker() -> None:
        try:
            report = await run_suite(
                model=body.model,
                tiers=body.tiers,
                think_modes=body.think,
                samples=body.samples,
                dimensions=body.dimensions,
                suite_version=SUITE_VERSION,
                surface_for=lambda tier, think: surface_for_request(body, tier, think),
                client_for=(None if owned_client is None else (lambda _t, _k, _task: owned_client)),
                router=loop_router,
                on_progress=queue.put_nowait,
                host_label=body.host_label,
                temperature=body.temperature,
                seed=body.seed,
            )
            report.generated_at = datetime.now(UTC).isoformat()
            await queue.put(("report", report))
        except Exception as exc:  # surface a failed run as a terminal error line
            logger.exception("eval run failed")
            await queue.put(("error", exc))
        finally:
            if owned_client is not None:
                await owned_client.aclose()
            await queue.put(_DONE)

    task = asyncio.create_task(_worker())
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
        # A finished task is a no-op to cancel; an abandoned one (the client went
        # away before the loop above drained _DONE) stops promptly instead of
        # running the suite to completion for no reader.
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task
        _eval_in_progress = False


@router.post("/v1/eval/run")
async def run_eval(body: EvalRunRequest) -> StreamingResponse:
    """Run the model-fitness suite and stream the result as NDJSON (#379).

    Arguments:
        body: The evaluation run request.

    Returns:
        A streaming NDJSON response of per-cell progress then the final report.

    Raises:
        APIError: 409 ``eval_in_progress`` when a run is already underway.
    """
    global _eval_in_progress
    if _eval_in_progress:
        raise APIError(
            status_code=409,
            message="an evaluation run is already in progress; retry when it finishes",
            type_="invalid_request_error",
            param=None,
            code="eval_in_progress",
        )
    _eval_in_progress = True
    return StreamingResponse(_run_and_stream(body), media_type="application/x-ndjson")
