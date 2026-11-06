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
import logging
import time
from collections.abc import AsyncIterator, Callable, Iterator
from pathlib import Path

import httpx
import pytest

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

    async def job() -> None:
        started.set()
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
        assert queue.pending_keys() == ["warm:a"] or queue.running_key() == "warm:a"
    finally:
        await queue.aclose()


async def test_the_lifespan_starts_and_closes_the_queue() -> None:
    """The app lifespan runs the worker for the process lifetime and closes it."""
    async with main.lifespan(app):
        assert background_work.is_running()
    assert not background_work.is_running()
