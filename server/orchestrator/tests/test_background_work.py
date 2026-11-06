# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Tests for the background model work queue that yields to live turns.

Note extraction and project pre-warms send prompts to the one served model, so
they run only while no live turn is using it, and only after a short idle grace.
A turn that starts while a job runs cancels the job and puts it back at the front
of the queue. These cover the queue itself and that every live turn (buffered,
streamed, failed before running, and voice) marks itself live and ends.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import threading
import time
from collections import OrderedDict
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from pathlib import Path

import httpx
import pytest
from starlette.requests import ClientDisconnect

from orchestrator import background_work as background_work_module
from orchestrator import main, panic, voice
from orchestrator.audio import get_stt_client, get_tts_client
from orchestrator.background_work import IDLE_GRACE_S, BackgroundModelWork, background_work
from orchestrator.main import app, get_model_client
from orchestrator.memory_capture import CaptureConfig
from orchestrator.model.testing import ScriptedModelClient, ScriptedStep
from orchestrator.model.types import ModelEvent, ModelRequest
from orchestrator.model_prefs import ModelPrefs
from orchestrator.store import InMemoryChatStore
from orchestrator.stt.testing import ScriptedSttClient
from orchestrator.stt.types import Transcript
from orchestrator.tts.testing import ScriptedTtsClient

# Short enough to keep the suite fast, long enough that "not yet" is observable.
_GRACE = 0.1
_TAG = "live:model"


async def _until(condition: Callable[[], bool], timeout: float = 3.0) -> None:
    """Wait until ``condition`` holds, failing the test after ``timeout`` seconds.

    Arguments:
        condition: Checked after each short sleep.
        timeout: The longest to wait, in seconds.
    """
    deadline = time.monotonic() + timeout
    while not condition():
        if time.monotonic() > deadline:
            pytest.fail("condition never held")
        await asyncio.sleep(0.005)


@pytest.fixture
async def work() -> AsyncIterator[BackgroundModelWork]:
    """Yield a started queue with a short idle grace, closed after the test."""
    queue = BackgroundModelWork(idle_grace_s=_GRACE)
    queue.start()
    try:
        yield queue
    finally:
        await queue.aclose()


def test_the_idle_grace_is_two_seconds() -> None:
    """The production grace matches the plan, and the singleton uses it."""
    assert IDLE_GRACE_S == 2.0
    assert background_work.idle_grace_s == IDLE_GRACE_S


async def test_job_runs_when_idle(work: BackgroundModelWork) -> None:
    """A job submitted with no live turn runs once the grace has passed."""
    ran = asyncio.Event()

    async def job() -> None:
        ran.set()

    work.submit("warm:a", job)
    await asyncio.wait_for(ran.wait(), 3.0)
    assert work.pending_keys() == []


async def test_live_turn_cancels_and_requeues_running_job(work: BackgroundModelWork) -> None:
    """A live turn cancels the running job, which reruns after the turn plus the grace."""
    starts: list[float] = []
    cancelled: list[bool] = []
    finished = asyncio.Event()

    async def job() -> None:
        starts.append(time.monotonic())
        if len(starts) == 1:
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                cancelled.append(True)
                raise
        finished.set()

    work.submit("extract:chat-1", job)
    await _until(lambda: len(starts) == 1)

    work.turn_started()
    await _until(lambda: cancelled == [True])
    assert work.pending_keys() == ["extract:chat-1"], "the cancelled job goes back in line"

    # Nothing runs while the turn is live, however long it takes.
    await asyncio.sleep(_GRACE * 3)
    assert len(starts) == 1

    ended = time.monotonic()
    work.turn_finished()
    await asyncio.sleep(0)
    assert len(starts) == 1, "the job waits out the grace before it reruns"
    await asyncio.wait_for(finished.wait(), 3.0)
    assert len(starts) == 2
    assert starts[1] - ended >= _GRACE * 0.9


async def test_requeued_job_goes_to_the_front(work: BackgroundModelWork) -> None:
    """A job cut off by a live turn reruns before work that was waiting behind it."""
    order: list[str] = []
    first_run = asyncio.Event()

    async def interrupted() -> None:
        order.append("interrupted")
        if not first_run.is_set():
            first_run.set()
            await asyncio.Event().wait()

    async def waiting() -> None:
        order.append("waiting")

    work.submit("a", interrupted)
    await asyncio.wait_for(first_run.wait(), 3.0)
    work.submit("b", waiting)
    work.turn_started()
    await _until(lambda: work.running_key() is None)
    work.turn_finished()
    await _until(lambda: len(order) == 3)
    assert order == ["interrupted", "interrupted", "waiting"]


async def test_same_key_replaces_pending(work: BackgroundModelWork) -> None:
    """A pending job with the same key is replaced and never runs."""
    runs: list[str] = []

    def make(name: str) -> Callable[[], asyncio.Future[None]]:
        async def job() -> None:
            runs.append(name)

        return job  # type: ignore[return-value]

    work.turn_started()
    work.submit("warm:x", make("old"))
    work.submit("other", make("other"))
    work.submit("warm:x", make("new"))
    assert work.pending_keys() == ["warm:x", "other"]
    work.turn_finished()

    await _until(lambda: len(runs) == 2)
    await asyncio.sleep(_GRACE)
    assert runs == ["new", "other"]


async def test_a_job_resubmitted_while_running_runs_again(work: BackgroundModelWork) -> None:
    """A newer job under the key of the running one is kept and runs after it."""
    runs: list[str] = []
    release = asyncio.Event()

    async def first() -> None:
        runs.append("first")
        await release.wait()

    async def second() -> None:
        runs.append("second")

    work.submit("warm:x", first)
    await _until(lambda: runs == ["first"])
    work.submit("warm:x", second)
    release.set()
    await _until(lambda: runs == ["first", "second"])


async def test_failure_is_logged_and_worker_survives(
    work: BackgroundModelWork, caplog: pytest.LogCaptureFixture
) -> None:
    """A job that raises is logged with its key, and the next job still runs."""
    ran = asyncio.Event()

    async def broken() -> None:
        raise RuntimeError("extraction blew up")

    async def healthy() -> None:
        ran.set()

    with caplog.at_level(logging.WARNING, logger="orchestrator.background_work"):
        work.submit("extract:broken", broken)
        work.submit("warm:ok", healthy)
        await asyncio.wait_for(ran.wait(), 3.0)

    assert "extract:broken" in caplog.text
    assert "extraction blew up" in caplog.text
    assert work.is_running()
    assert work.pending_keys() == []


async def test_skips_while_locked(
    work: BackgroundModelWork, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Nothing runs while the orchestrator is locked; the job waits for the unlock."""
    locked = True
    monkeypatch.setattr(panic, "is_locked", lambda: locked)
    ran = asyncio.Event()

    async def job() -> None:
        ran.set()

    work.submit("extract:chat-1", job)
    await asyncio.sleep(_GRACE * 4)
    assert not ran.is_set()
    assert work.pending_keys() == ["extract:chat-1"]

    locked = False
    await asyncio.wait_for(ran.wait(), 3.0)


async def test_skips_while_the_store_key_is_missing(
    work: BackgroundModelWork, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With store encryption on and no key delivered yet, nothing runs either."""
    unlocked = False
    monkeypatch.setattr(background_work_module.crypto, "encryption_enabled", lambda: True)
    monkeypatch.setattr(background_work_module.crypto, "is_unlocked", lambda: unlocked)
    ran = asyncio.Event()

    async def job() -> None:
        ran.set()

    work.submit("warm:a", job)
    await asyncio.sleep(_GRACE * 4)
    assert not ran.is_set()

    unlocked = True
    await asyncio.wait_for(ran.wait(), 3.0)


async def test_aclose_cancels_cleanly() -> None:
    """Closing cancels the running job and leaves no task behind, without spinning."""
    queue = BackgroundModelWork(idle_grace_s=_GRACE)
    queue.start()
    started = asyncio.Event()
    cancelled = asyncio.Event()

    async def job() -> None:
        started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            cancelled.set()
            raise

    queue.submit("warm:a", job)
    await asyncio.wait_for(started.wait(), 3.0)
    queue.submit("warm:b", job)

    # A close that spun on finished tasks would never return; bound it.
    await asyncio.wait_for(queue.aclose(), 1.0)

    assert cancelled.is_set()
    assert not queue.is_running()
    assert queue.running_key() is None
    assert queue.pending_keys() == []
    assert asyncio.all_tasks() == {asyncio.current_task()}

    # Closing twice, or closing a queue that never started, is harmless.
    await asyncio.wait_for(queue.aclose(), 1.0)
    await asyncio.wait_for(BackgroundModelWork().aclose(), 1.0)


async def test_aclose_survives_a_job_that_swallows_its_cancel() -> None:
    """A job that ignores its cancel once still lets the close finish."""
    queue = BackgroundModelWork(idle_grace_s=_GRACE)
    queue.start()
    started = asyncio.Event()

    async def stubborn() -> None:
        started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            await asyncio.sleep(0)

    queue.submit("warm:a", stubborn)
    await asyncio.wait_for(started.wait(), 3.0)
    await asyncio.wait_for(queue.aclose(), 1.0)
    assert asyncio.all_tasks() == {asyncio.current_task()}


async def test_turn_counts_work_without_a_started_worker() -> None:
    """A turn on a queue that never started only counts, and never raises."""
    queue = BackgroundModelWork()
    queue.turn_started()
    queue.turn_started()
    assert queue.live_turns == 2
    queue.turn_finished()
    queue.turn_finished()
    assert queue.live_turns == 0


async def test_an_unbalanced_turn_finished_does_not_go_negative() -> None:
    """An extra finish is ignored rather than letting work run under a live turn."""
    queue = BackgroundModelWork()
    queue.turn_finished()
    assert queue.live_turns == 0


async def test_live_turn_context_marks_and_ends_the_turn() -> None:
    """The context manager form ends the turn however its block ends."""
    queue = BackgroundModelWork()
    with pytest.raises(RuntimeError):
        async with queue.live_turn():
            assert queue.live_turns == 1
            raise RuntimeError("turn failed")
    assert queue.live_turns == 0


# --- the live turns mark themselves ------------------------------------------


class _LiveProbe(ScriptedModelClient):
    """A scripted client that records how many live turns are open at each call."""

    def __init__(self) -> None:
        super().__init__(matcher=lambda _request: ScriptedStep(text="Okay, done."))
        self.live: list[int] = []

    async def stream(self, request: ModelRequest) -> AsyncIterator[ModelEvent]:
        """Record the live turn count, then answer as scripted.

        Arguments:
            request: The model request.

        Yields:
            The scripted events.
        """
        self.live.append(background_work.live_turns)
        async for event in super().stream(request):
            yield event


@pytest.fixture
def probe(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[_LiveProbe]:
    """Run every turn on ``_TAG`` against a probing model client."""
    monkeypatch.setattr(main, "model_prefs", ModelPrefs(tmp_path / "prefs.json"))
    monkeypatch.setenv("SOTTO_MODEL", _TAG)
    monkeypatch.setattr("orchestrator.main.store", InMemoryChatStore())
    monkeypatch.setattr("orchestrator.main._default_project_id", None)
    client = _LiveProbe()
    app.dependency_overrides[get_model_client] = lambda: client
    app.dependency_overrides[voice.get_model_client] = lambda: client
    assert background_work.live_turns == 0
    yield client
    app.dependency_overrides.pop(get_model_client, None)
    app.dependency_overrides.pop(voice.get_model_client, None)


@pytest.fixture
async def http() -> AsyncIterator[httpx.AsyncClient]:
    """Yield an ASGI-backed HTTP client bound to the app."""
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as ac:
        yield ac


async def test_a_buffered_turn_is_live_while_it_runs(
    probe: _LiveProbe, http: httpx.AsyncClient
) -> None:
    """The buffered completion is a live turn until it returns."""
    response = await http.post(
        "/v1/chat/completions",
        json={"model": "sotto", "messages": [{"role": "user", "content": "hi"}]},
    )
    assert response.status_code == 200
    assert probe.live == [1, 1], "the reply and the title both run inside the live turn"
    assert background_work.live_turns == 0


async def test_a_streamed_turn_is_live_until_its_last_byte(
    probe: _LiveProbe, http: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The streamed reply, its capture, and its title all run inside the live turn."""
    monkeypatch.setattr(main, "_capture_config", CaptureConfig(enabled=True))
    response = await http.post(
        "/v1/chat/completions",
        json={
            "model": "sotto",
            "stream": True,
            "messages": [{"role": "user", "content": "I live in Lisbon"}],
        },
    )
    assert response.status_code == 200
    assert response.text
    assert probe.live == [1, 1, 1]
    assert background_work.live_turns == 0


async def test_a_turn_that_fails_before_running_ends_its_live_turn(
    probe: _LiveProbe, http: httpx.AsyncClient
) -> None:
    """A routing failure after the model was read still ends the live turn."""
    response = await http.post(
        "/v1/chat/completions",
        json={"model": "sotto", "messages": [{"role": "user", "content": "hi"}]},
        headers={"X-Sotto-Project-Id": "no-such-project"},
    )
    assert response.status_code == 404
    assert background_work.live_turns == 0


async def test_a_voice_turn_is_live_while_it_replies(
    probe: _LiveProbe, http: httpx.AsyncClient
) -> None:
    """The voice reply runs inside a live turn, which ends with the reply."""
    stt = ScriptedSttClient([Transcript(text="what time is it", duration=1.0, model="parakeet")])  # type: ignore[arg-type]
    tts = ScriptedTtsClient([b"OpusHead", b"OpusTags", b"audio"])  # type: ignore[arg-type]
    app.dependency_overrides[get_stt_client] = lambda: stt
    app.dependency_overrides[get_tts_client] = lambda: tts
    try:
        headers = {"X-Sotto-Contract": "1"}
        audio = asyncio.create_task(
            http.get("/v1/voice/turn/live-turn/audio", headers={**headers, "Accept": "audio/ogg"})
        )
        drive = await http.post(
            "/v1/voice/turn?turn_id=live-turn",
            content=b"ogg-opus-uplink",
            headers={**headers, "Content-Type": "audio/ogg; codecs=opus"},
        )
        await audio
    finally:
        app.dependency_overrides.pop(get_stt_client, None)
        app.dependency_overrides.pop(get_tts_client, None)
    assert drive.status_code == 200
    assert probe.live == [1]
    assert background_work.live_turns == 0


async def test_a_live_turn_preempts_a_running_background_job(
    probe: _LiveProbe, http: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A completion that arrives while a job runs cancels it and puts it back in line."""
    queue = BackgroundModelWork(idle_grace_s=_GRACE)
    started = asyncio.Event()
    cancelled = asyncio.Event()
    runs = 0

    async def job() -> None:
        nonlocal runs
        runs += 1
        started.set()
        if runs > 1:
            return
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            cancelled.set()
            raise

    monkeypatch.setattr(main, "background_work", queue)
    queue.start()
    try:
        queue.submit("warm:a", job)
        await asyncio.wait_for(started.wait(), 3.0)
        response = await http.post(
            "/v1/chat/completions",
            json={"model": "sotto", "messages": [{"role": "user", "content": "hi"}]},
        )
        assert response.status_code == 200
        assert cancelled.is_set()
        assert queue.live_turns == 0
        # The cancelled job runs again once the turn is over and the grace has passed.
        await _until(lambda: runs == 2)
    finally:
        await queue.aclose()


async def test_the_lifespan_starts_and_closes_the_queue() -> None:
    """The app lifespan runs the worker for the process lifetime and closes it."""
    async with main.lifespan(app):
        assert background_work.is_running()
    assert not background_work.is_running()


# --- fix round 1: panic, resubmits, switches, anchors, voice, streamed release ---


async def test_resubmitting_the_same_function_while_it_runs_runs_it_again(
    work: BackgroundModelWork,
) -> None:
    """A submit of the very function that is running is a new request, not a requeue."""
    runs = 0
    release = asyncio.Event()

    async def job() -> None:
        nonlocal runs
        runs += 1
        if runs == 1:
            await release.wait()

    work.submit("warm:x", job)
    await _until(lambda: runs == 1)
    work.submit("warm:x", job)
    release.set()
    await _until(lambda: runs == 2)
    await asyncio.sleep(_GRACE * 2)
    assert runs == 2
    assert work.pending_keys() == []


async def test_a_requeue_is_dropped_when_the_job_finished_before_its_cancel(
    work: BackgroundModelWork,
) -> None:
    """A job that ends in the same step a turn cancels it does not run twice."""
    runs = 0

    async def job() -> None:
        nonlocal runs
        runs += 1

    work.submit("warm:x", job)
    # Wait until the job task exists and has finished, before the worker settles it.
    await _until(lambda: runs == 1)
    work.turn_started()
    work.turn_finished()
    await asyncio.sleep(_GRACE * 3)
    assert runs == 1
    assert work.pending_keys() == []


async def test_a_panic_lock_mid_job_cancels_and_requeues_it(
    work: BackgroundModelWork,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A lock from the panic thread stops the running job, which reruns after unlock."""
    locked = False
    monkeypatch.setattr(panic, "is_locked", lambda: locked)
    runs = 0
    cancelled = asyncio.Event()
    second_run = asyncio.Event()

    async def job() -> None:
        nonlocal runs
        runs += 1
        if runs > 1:
            second_run.set()
            return
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            cancelled.set()
            raise

    work.submit("extract:chat-1", job)
    work.submit("warm:b", job)
    await _until(lambda: runs == 1)

    locked = True
    with caplog.at_level(logging.INFO, logger="orchestrator.background_work"):
        # panic.lock runs its closers on a worker thread; this waits for the unwind.
        await asyncio.to_thread(work.pause_for_panic)
        assert cancelled.is_set(), "the pause returns once the job has unwound"
        assert work.running_key() is None
    assert work.pending_keys() == ["extract:chat-1", "warm:b"]
    assert "panic lock" in caplog.text
    assert "yielded to a live turn" not in caplog.text

    await asyncio.sleep(_GRACE * 3)
    assert runs == 1, "nothing runs while locked"

    locked = False
    await asyncio.wait_for(second_run.wait(), 3.0)


async def test_pause_for_panic_on_the_loop_only_cancels(work: BackgroundModelWork) -> None:
    """Called on the event loop itself it cannot wait, so it cancels and requeues."""
    started = asyncio.Event()

    async def job() -> None:
        started.set()
        await asyncio.Event().wait()

    work.submit("warm:a", job)
    await asyncio.wait_for(started.wait(), 3.0)
    work.pause_for_panic()
    assert work.pending_keys() == ["warm:a"]


def test_pause_for_panic_without_a_loop_is_a_no_op() -> None:
    """A queue that never started has nothing to stop."""
    BackgroundModelWork().pause_for_panic()


async def test_the_panic_lock_pauses_background_work_before_the_stores_close(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The pause is a panic closer registered ahead of the store closers, and runs on lock."""
    real_register = panic.register_closer
    registered: list[object] = []
    monkeypatch.setattr(panic, "register_closer", registered.append)
    monkeypatch.setattr(panic, "register_epoch_bumper", lambda bump: None)
    main._register_panic_teardown()
    assert main._pause_background_work in registered
    assert registered.index(main._pause_background_work) < registered.index(main.store.close)

    queue = BackgroundModelWork(idle_grace_s=_GRACE)
    monkeypatch.setattr(main, "background_work", queue)
    panic.reset_for_test()
    real_register(main._pause_background_work)
    started = asyncio.Event()
    cancelled = asyncio.Event()

    async def job() -> None:
        started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            cancelled.set()
            raise

    queue.start()
    try:
        queue.submit("warm:a", job)
        await asyncio.wait_for(started.wait(), 3.0)
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            assert (await client.post("/v1/lock")).status_code == 200
            assert cancelled.is_set()
            assert queue.pending_keys() == ["warm:a"]
            assert (await client.post("/v1/unlock", json={})).status_code == 200
    finally:
        panic.reset_for_test()
        await queue.aclose()


async def test_the_grace_restarts_when_the_lock_clears(
    work: BackgroundModelWork, monkeypatch: pytest.MonkeyPatch
) -> None:
    """After an unlock a job waits a full grace, so it does not race the first turn."""
    locked = True
    monkeypatch.setattr(panic, "is_locked", lambda: locked)
    ran: list[float] = []

    async def job() -> None:
        ran.append(time.monotonic())

    work.submit("warm:a", job)
    await asyncio.sleep(_GRACE * 3)
    locked = False
    unlocked_at = time.monotonic()
    await _until(lambda: bool(ran))
    # The worker notices the unlock at its next look (up to one grace later), and
    # then waits a whole grace from there.
    assert ran[0] - unlocked_at >= _GRACE * 0.9


async def test_aclose_reraises_a_cancel_aimed_at_its_caller() -> None:
    """A caller cancelled while closing the queue stays cancelled."""
    queue = BackgroundModelWork(idle_grace_s=_GRACE)
    queue.start()
    started = asyncio.Event()

    async def stubborn() -> None:
        started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            await asyncio.sleep(0.5)

    queue.submit("warm:a", stubborn)
    await asyncio.wait_for(started.wait(), 3.0)
    closer = asyncio.create_task(queue.aclose())
    await asyncio.sleep(0.05)
    closer.cancel()
    with pytest.raises(asyncio.CancelledError):
        await closer
    await asyncio.sleep(0.6)
    assert queue.pending_keys() == []


async def test_a_switch_preempts_a_running_job(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A model switch is live for its whole run, and its anchor is live while it runs."""
    from orchestrator import models_rest

    queue = BackgroundModelWork(idle_grace_s=_GRACE)
    monkeypatch.setattr(models_rest, "background_work", queue)
    monkeypatch.setattr(main, "model_prefs", ModelPrefs(tmp_path / "prefs.json"))
    pin_gate = asyncio.Event()
    anchor_gate = asyncio.Event()
    live_during: dict[str, int] = {}

    class _Switching:
        async def list_models(self) -> list[dict[str, object]]:
            return [{"name": "next:model", "size": 1, "modified_at": "2026-01-01T00:00:00Z"}]

        async def loaded_models(self) -> list[dict[str, object]]:
            return [{"name": "next:model", "size_vram": 1, "expires_at": None}]

        async def pin(self, model: str) -> None:
            live_during["pin"] = queue.live_turns
            await pin_gate.wait()

        async def unload(self, model: str) -> None:
            return None

    async def anchor(_client: object, _model: str) -> None:
        live_during["anchor"] = queue.live_turns
        await anchor_gate.wait()

    runs = 0
    cancelled = asyncio.Event()

    async def job() -> None:
        nonlocal runs
        runs += 1
        if runs > 1:
            return
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            cancelled.set()
            raise

    fake = _Switching()
    app.dependency_overrides[models_rest.get_model_management_client] = lambda: fake
    app.dependency_overrides[models_rest.get_prompt_anchor] = lambda: anchor
    queue.start()
    try:
        queue.submit("extract:chat-1", job)
        await _until(lambda: runs == 1)
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            switch = asyncio.create_task(
                client.post("/v1/models/active", json={"model": "next:model"})
            )
            await _until(lambda: "pin" in live_during)
            assert cancelled.is_set(), "the switch stops the running job"
            assert queue.pending_keys() == ["extract:chat-1"]
            pin_gate.set()
            assert (await switch).status_code == 200
            await _until(lambda: "anchor" in live_during)
            assert live_during == {"pin": 1, "anchor": 1}
            await asyncio.sleep(_GRACE * 3)
            assert runs == 1, "nothing runs while the anchor does"
            anchor_gate.set()
            await _until(lambda: runs == 2)
            assert queue.live_turns == 0
    finally:
        app.dependency_overrides.pop(models_rest.get_model_management_client, None)
        app.dependency_overrides.pop(models_rest.get_prompt_anchor, None)
        await models_rest.wait_for_pending_anchors()
        await models_rest.cancel_pending_releases()
        await queue.aclose()


async def test_a_switch_takes_the_old_models_waiting_warms(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A saved switch takes the warms keyed to the old model; other work stays queued.

    A warm that names no chat to warm again (here a bare function) is not queued
    again; ``test_project_warm`` covers a chat's warm, which is.
    """
    from orchestrator import models_rest

    queue = BackgroundModelWork()
    monkeypatch.setattr(models_rest, "background_work", queue)
    monkeypatch.setattr(main, "background_work", queue)
    monkeypatch.setattr(main, "model_prefs", ModelPrefs(tmp_path / "prefs.json"))
    monkeypatch.setenv("SOTTO_MODEL", "old:model")

    class _Switching:
        async def list_models(self) -> list[dict[str, object]]:
            return [{"name": "next:model", "size": 1, "modified_at": "2026-01-01T00:00:00Z"}]

        async def loaded_models(self) -> list[dict[str, object]]:
            return [{"name": "next:model", "size_vram": 1, "expires_at": None}]

        async def pin(self, model: str) -> None:
            return None

        async def unload(self, model: str) -> None:
            return None

    async def anchor(_client: object, _model: str) -> None:
        return None

    async def job() -> None:
        return None

    queue.submit("warm:old-chat", job)
    queue.submit("extract:chat-1", job)
    queue.submit("warm-project:p1", job)
    queue.submit(main.REANCHOR_KEY, job, low_priority=True)
    fake = _Switching()
    app.dependency_overrides[models_rest.get_model_management_client] = lambda: fake
    app.dependency_overrides[models_rest.get_prompt_anchor] = lambda: anchor
    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            response = await client.post("/v1/models/active", json={"model": "next:model"})
    finally:
        app.dependency_overrides.pop(models_rest.get_model_management_client, None)
        app.dependency_overrides.pop(models_rest.get_prompt_anchor, None)
        await models_rest.wait_for_pending_anchors()
        await models_rest.cancel_pending_releases()

    assert response.status_code == 200
    assert queue.pending_keys() == ["extract:chat-1", "warm-project:p1", main.REANCHOR_KEY]


async def test_an_anchor_cancelled_before_it_ran_ends_its_live_mark(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A scheduled anchor that never ran still gives its live mark back."""
    from orchestrator import models_rest

    queue = BackgroundModelWork(idle_grace_s=_GRACE)
    monkeypatch.setattr(models_rest, "background_work", queue)

    async def anchor(_client: object, _model: str) -> None:
        await asyncio.Event().wait()

    models_rest.schedule_anchor("a:model", object(), anchor)  # type: ignore[arg-type]
    assert queue.live_turns == 1
    # A second anchor cancels the first before it ever ran.
    models_rest.schedule_anchor("a:model", object(), anchor)  # type: ignore[arg-type]
    await models_rest.cancel_pending_anchors()
    await asyncio.sleep(0)
    assert queue.live_turns == 0


class _LiveSttProbe(ScriptedSttClient):
    """A scripted recognizer that records the live turn count when it transcribes."""

    def __init__(self, transcripts: list[Transcript]) -> None:
        super().__init__(transcripts)  # type: ignore[arg-type]
        self.live: list[int] = []

    async def transcribe(self, request: object) -> Transcript:
        """Record the live turn count, then answer as scripted.

        Arguments:
            request: The transcription request.

        Returns:
            The next scripted transcript.
        """
        self.live.append(background_work.live_turns)
        return await super().transcribe(request)  # type: ignore[arg-type]


async def test_a_voice_turn_is_live_from_its_start(
    probe: _LiveProbe, http: httpx.AsyncClient
) -> None:
    """The voice turn is live before speech recognition and recall, not only at the model."""
    stt = _LiveSttProbe([Transcript(text="what time is it", duration=1.0, model="parakeet")])
    tts = ScriptedTtsClient([b"OpusHead", b"OpusTags", b"audio"])  # type: ignore[arg-type]
    app.dependency_overrides[get_stt_client] = lambda: stt
    app.dependency_overrides[get_tts_client] = lambda: tts
    try:
        headers = {"X-Sotto-Contract": "1"}
        audio = asyncio.create_task(
            http.get("/v1/voice/turn/early-turn/audio", headers={**headers, "Accept": "audio/ogg"})
        )
        drive = await http.post(
            "/v1/voice/turn?turn_id=early-turn",
            content=b"ogg-opus-uplink",
            headers={**headers, "Content-Type": "audio/ogg; codecs=opus"},
        )
        await audio
    finally:
        app.dependency_overrides.pop(get_stt_client, None)
        app.dependency_overrides.pop(get_tts_client, None)
    assert drive.status_code == 200
    assert stt.live == [1]
    assert probe.live == [1], "the model hold does not mark the turn a second time"
    assert background_work.live_turns == 0


def _live_streamed_response(
    queue: BackgroundModelWork,
    content: AsyncIterator[str],
    on_close: Callable[[], None] | None = None,
) -> main._LeaseReleasingStreamingResponse:
    """Build a streamed reply whose lease ends a live turn on ``queue``, as a turn's does."""
    from orchestrator.model_usage import model_usage

    queue.turn_started()
    lease = model_usage.acquire(_TAG, on_release=queue.turn_finished)
    return main._LeaseReleasingStreamingResponse(
        content, lease=lease, media_type="text/event-stream", headers={}, on_close=on_close
    )


async def test_a_streamed_reply_whose_on_close_raises_still_releases() -> None:
    """A failing close hook cannot leak the lease and keep background work off."""
    from orchestrator.model_usage import model_usage

    queue = BackgroundModelWork()

    async def body() -> AsyncIterator[str]:
        yield "data: hi\n\n"

    def broken_close() -> None:
        raise RuntimeError("forgetting the pending title failed")

    response = _live_streamed_response(queue, body(), on_close=broken_close)

    async def send(_message: object) -> None:
        return None

    async def receive() -> dict[str, str]:
        await asyncio.Event().wait()
        return {"type": "http.disconnect"}

    scope = {"type": "http", "asgi": {"spec_version": "2.4"}}
    with pytest.raises(RuntimeError, match="pending title"):
        await response(scope, receive, send)  # type: ignore[arg-type]
    assert model_usage.in_use(_TAG) == 0
    assert queue.live_turns == 0


async def test_a_client_disconnect_mid_stream_ends_the_live_turn_on_a_failed_send() -> None:
    """A phone that drops the stream part way ends the turn, so background work resumes.

    On ASGI 2.4 the server reports a disconnect by failing the next send.
    """
    from orchestrator.model_usage import model_usage

    queue = BackgroundModelWork()
    sent: list[bytes] = []

    async def body() -> AsyncIterator[str]:
        yield "data: one\n\n"
        yield "data: two\n\n"
        yield "data: three\n\n"

    response = _live_streamed_response(queue, body())

    async def send(message: dict[str, object]) -> None:
        if message["type"] == "http.response.body" and message.get("body"):
            if sent:
                assert queue.live_turns == 1, "the turn is live while it streams"
                raise OSError("the phone went away")
            sent.append(message["body"])  # type: ignore[arg-type]

    async def receive() -> dict[str, str]:
        await asyncio.Event().wait()
        return {"type": "http.disconnect"}

    scope = {"type": "http", "asgi": {"spec_version": "2.4"}}
    with pytest.raises(ClientDisconnect):
        await response(scope, receive, send)  # type: ignore[arg-type]
    assert sent == [b"data: one\n\n"]
    assert model_usage.in_use(_TAG) == 0
    assert queue.live_turns == 0


async def test_a_client_disconnect_mid_stream_ends_the_live_turn_on_a_disconnect_message() -> None:
    """Before ASGI 2.4 the disconnect arrives on receive, and the stream is cancelled."""
    from orchestrator.model_usage import model_usage

    queue = BackgroundModelWork()
    first_sent = asyncio.Event()

    async def body() -> AsyncIterator[str]:
        yield "data: one\n\n"
        await asyncio.Event().wait()
        yield "data: never\n\n"

    response = _live_streamed_response(queue, body())

    async def send(message: dict[str, object]) -> None:
        if message["type"] == "http.response.body" and message.get("body"):
            first_sent.set()

    async def receive() -> dict[str, str]:
        await first_sent.wait()
        assert queue.live_turns == 1, "the turn is live while it streams"
        return {"type": "http.disconnect"}

    scope = {"type": "http", "asgi": {"spec_version": "2.0"}}
    await asyncio.wait_for(response(scope, receive, send), 3.0)  # type: ignore[arg-type]
    assert first_sent.is_set()
    assert model_usage.in_use(_TAG) == 0
    assert queue.live_turns == 0


class _ThreadSpy(OrderedDict):  # type: ignore[type-arg]
    """A queue map that records the thread of every write made to it."""

    def __init__(self) -> None:
        super().__init__()
        self.writers: list[int] = []

    def __setitem__(self, key: object, value: object) -> None:
        self.writers.append(threading.get_ident())
        super().__setitem__(key, value)


async def test_submit_from_another_thread_reaches_the_worker(work: BackgroundModelWork) -> None:
    """A sync route submits from a worker thread; the queue is only written on the loop."""
    spy = _ThreadSpy()
    work._pending = spy
    ran = asyncio.Event()
    loop_thread = threading.get_ident()

    async def job() -> None:
        ran.set()

    await asyncio.to_thread(work.submit, "warm:thread", job)
    await asyncio.wait_for(ran.wait(), 3.0)

    assert spy.writers, "the submission reached the queue"
    assert set(spy.writers) == {loop_thread}, "every write happened on the loop's thread"


def test_discard_pending_drops_the_waiting_jobs() -> None:
    """The waiting jobs can be dropped without closing the queue."""
    queue = BackgroundModelWork()

    async def job() -> None:
        return None

    queue.submit("warm:a", job)
    queue.submit("warm:b", job)
    queue.discard_pending()

    assert queue.pending_keys() == []


async def test_a_refused_switch_does_not_preempt_a_running_job(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A switch to a model that cannot chat is refused before it marks itself live."""
    from orchestrator import models_rest

    queue = BackgroundModelWork(idle_grace_s=_GRACE)
    monkeypatch.setattr(models_rest, "background_work", queue)
    monkeypatch.setattr(main, "model_prefs", ModelPrefs(tmp_path / "prefs.json"))

    class _Embedder:
        async def list_models(self) -> list[dict[str, object]]:
            return [{"name": "embed:model", "size": 1, "capabilities": ["embedding"]}]

    runs = 0
    cancelled = asyncio.Event()
    release = asyncio.Event()

    async def job() -> None:
        nonlocal runs
        runs += 1
        try:
            await release.wait()
        except asyncio.CancelledError:
            cancelled.set()
            raise

    fake = _Embedder()
    app.dependency_overrides[models_rest.get_model_management_client] = lambda: fake
    queue.start()
    try:
        queue.submit("extract:chat-1", job)
        await _until(lambda: runs == 1)
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            response = await client.post("/v1/models/active", json={"model": "embed:model"})
        assert response.status_code == 400
        assert response.json()["error"]["code"] == "model_not_chat_capable"
        assert not cancelled.is_set(), "a refused switch leaves the running job alone"
        assert queue.running_key() == "extract:chat-1"
        assert queue.live_turns == 0
        release.set()
        await _until(lambda: queue.running_key() is None)
        assert runs == 1
    finally:
        app.dependency_overrides.pop(models_rest.get_model_management_client, None)
        await queue.aclose()


# --- low-priority jobs and store threads (PR 2 final review) -------------------


async def test_a_low_priority_job_runs_after_the_normal_ones() -> None:
    """A low-priority job waits behind every normal job, even one submitted later."""
    work = BackgroundModelWork(idle_grace_s=0.0)
    order: list[str] = []

    def job(name: str) -> Callable[[], Awaitable[None]]:
        async def run() -> None:
            order.append(name)

        return run

    work.submit("reanchor", job("reanchor"), low_priority=True)
    work.submit("extract:chat-1", job("extract"))
    work.submit("warm:b", job("warm"))
    assert work.pending_keys() == ["extract:chat-1", "warm:b", "reanchor"]

    work.start()
    try:
        await _until(lambda: len(order) == 3)
    finally:
        await work.aclose()
    assert order == ["extract", "warm", "reanchor"]


async def test_a_normal_submission_lifts_a_waiting_low_priority_job() -> None:
    """The same work asked for at normal priority is no longer left for last."""
    work = BackgroundModelWork()

    async def job() -> None:
        return None

    work.submit("warm:a", job, low_priority=True)
    work.submit("warm:b", job)
    work.submit("warm:a", job)
    assert work.pending_keys() == ["warm:a", "warm:b"]
    # A low-priority resubmission never lowers a waiting normal job.
    work.submit("warm:a", job, low_priority=True)
    assert work.pending_keys() == ["warm:a", "warm:b"]


async def test_a_panic_pause_waits_for_a_store_call_already_in_its_thread(
    work: BackgroundModelWork,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A cancel does not stop a store write in its thread, so the pause waits for it."""
    monkeypatch.setattr(panic, "is_locked", lambda: False)
    entered = threading.Event()
    release = threading.Event()
    finished = threading.Event()

    def write() -> None:
        entered.set()
        release.wait(5)
        finished.set()

    async def job() -> None:
        await background_work_module.store_call(write)

    work.submit("extract:chat-1", job)
    await _until(entered.is_set)
    threading.Timer(0.2, release.set).start()

    await asyncio.to_thread(work.pause_for_panic)

    assert finished.is_set(), "the pause returned while the store write was still running"


async def test_a_panic_pause_waits_for_the_extraction_scan_in_its_thread(
    work: BackgroundModelWork,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The quiet-chat scan reads the store on a thread, so the pause waits for it too."""
    from orchestrator.note_extraction import extraction_loop

    monkeypatch.setattr(panic, "is_locked", lambda: False)
    entered = threading.Event()
    release = threading.Event()
    finished = threading.Event()

    def scan() -> None:
        if entered.is_set():
            return
        entered.set()
        release.wait(5)
        finished.set()

    loop = asyncio.create_task(extraction_loop(scan, interval_s=0.01))
    try:
        await _until(entered.is_set)
        threading.Timer(0.2, release.set).start()

        await asyncio.to_thread(work.pause_for_panic)

        assert finished.is_set(), "the pause returned while the scan was still reading"
    finally:
        release.set()
        loop.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await loop
