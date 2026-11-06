# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Tests for pre-warming a chat's prompt (agent-loop.md section 7.5).

Opening a chat (``POST /v1/chats/{id}/warm``) and changing a project's notes both
queue a warm of the exact system message the next turn will send, keyed by its
hash, so two chats with the same block share one warm. The warm runs through the
background model work queue, so it never delays a live turn: a turn that starts
while a warm runs cancels it, and it runs again once the turn is over.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncIterator, Callable, Iterator
from pathlib import Path

import httpx
import pytest

from orchestrator import main
from orchestrator.agent import _DEFAULT_ASSEMBLER
from orchestrator.background_work import BackgroundModelWork
from orchestrator.chat_organization import NOTES_SESSION_GAP_S
from orchestrator.chat_titles import is_title_request
from orchestrator.main import app, get_model_client
from orchestrator.model.types import Completed, ModelEvent, ModelRequest, TextDelta
from orchestrator.model_prefs import ModelPrefs
from orchestrator.model_usage import model_usage
from orchestrator.prompt_anchor import ANCHOR_TOKENS, warm_key
from orchestrator.store import ChatStore

pytestmark = pytest.mark.usefixtures("isolated_memory_store")

_TAG = "warm:model"
# Short enough to keep the suite fast, long enough that "not yet" is observable.
_GRACE = 0.05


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


class _Recorder:
    """A model client that records every request and answers each with one word.

    While ``gate`` is set to an event, every anchor request waits on it before it
    answers, so a test can hold a warm mid-run.
    """

    def __init__(self) -> None:
        self.requests: list[ModelRequest] = []
        self.gate: asyncio.Event | None = None

    async def stream(self, request: ModelRequest) -> AsyncIterator[ModelEvent]:
        """Record the request, wait on the gate for an anchor, then answer.

        Arguments:
            request: The model request.

        Yields:
            One text delta and the terminal event.
        """
        self.requests.append(request)
        if self.gate is not None and _is_anchor(request):
            await self.gate.wait()
        yield TextDelta(text="ok")
        yield Completed(finish_reason="stop")

    def anchors(self) -> list[ModelRequest]:
        """Return the anchor requests seen so far."""
        return [r for r in self.requests if _is_anchor(r)]

    def turns(self) -> list[ModelRequest]:
        """Return the turn requests seen so far (not anchors, not titles)."""
        return [r for r in self.requests if not _is_anchor(r) and not is_title_request(r)]


def _is_anchor(request: ModelRequest) -> bool:
    """Whether a request is a prompt-cache anchor: one token, one token asked for."""
    return request.max_tokens == 1 and request.messages[-1].content in ANCHOR_TOKENS


def _system(request: ModelRequest) -> str:
    """The system message text of a recorded request."""
    assert request.messages[0].role == "system"
    return request.messages[0].content or ""


def _key_of(request: ModelRequest) -> str:
    """The warm key of the prompt a recorded request starts with."""
    return warm_key(request.messages[0], request.tools)


@pytest.fixture
def model(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[_Recorder]:
    """Serve every turn and every warm on ``_TAG`` through one recording client."""
    monkeypatch.setattr(main, "model_prefs", ModelPrefs(tmp_path / "prefs.json"))
    monkeypatch.setenv("SOTTO_MODEL", _TAG)
    recorder = _Recorder()
    monkeypatch.setattr(main, "_model_client", recorder)
    app.dependency_overrides[get_model_client] = lambda: recorder
    yield recorder
    app.dependency_overrides.pop(get_model_client, None)


@pytest.fixture
async def queue(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[BackgroundModelWork]:
    """Run the background work on a fresh, started queue with a short grace."""
    work = BackgroundModelWork(idle_grace_s=_GRACE)
    monkeypatch.setattr(main, "background_work", work)
    work.start()
    try:
        yield work
    finally:
        await work.aclose()


@pytest.fixture
def idle_queue(monkeypatch: pytest.MonkeyPatch) -> BackgroundModelWork:
    """Collect background work on a fresh queue that never runs it."""
    work = BackgroundModelWork()
    monkeypatch.setattr(main, "background_work", work)
    return work


async def _turn(
    client: httpx.AsyncClient, text: str, *, project_id: str, chat_id: str | None = None
) -> httpx.Response:
    """Send one buffered turn in a project.

    Arguments:
        client: The ASGI-backed HTTP client.
        text: The user message.
        project_id: The project to route to.
        chat_id: The chat to continue, or None to start one.

    Returns:
        The response.
    """
    headers = {"X-Sotto-Project-Id": project_id}
    if chat_id is not None:
        headers["X-Sotto-Chat-Id"] = chat_id
    body = {"model": "sotto", "messages": [{"role": "user", "content": text}]}
    response = await client.post("/v1/chat/completions", json=body, headers=headers)
    assert response.status_code == 200, response.text
    return response


async def test_warm_route_submits_anchor_for_chat_system_message(
    client: httpx.AsyncClient,
    isolated_store: ChatStore,
    model: _Recorder,
    queue: BackgroundModelWork,
) -> None:
    """The warm sends the frozen block of a live session, the very prompt of its next turn."""
    project = isolated_store.create_project("Garden", instructions="Plan the beds.")
    isolated_store.add_note(project.id, None, "The tomatoes go in the north bed.")
    first = await _turn(client, "what goes where?", project_id=project.id)
    chat_id = first.headers["x-sotto-chat-id"]
    # A note added mid-session does not reach the chat's frozen block.
    isolated_store.add_note(project.id, None, "The basil goes by the door.")
    frozen = isolated_store.get_chat(chat_id)
    assert frozen is not None and frozen.notes_session_at is not None

    response = await client.post(f"/v1/chats/{chat_id}/warm")
    assert response.status_code == 202
    await _until(lambda: len(model.anchors()) == 2)
    second = await _turn(client, "and the herbs?", project_id=project.id, chat_id=chat_id)
    assert second.status_code == 200

    warm = model.anchors()
    assert [r.model for r in warm] == [_TAG, _TAG]
    assert _system(warm[0]) == _system(warm[1])
    assert "The tomatoes go in the north bed." in _system(warm[0])
    assert "The basil goes by the door." not in _system(warm[0])
    # Byte for byte the system message and tools the chat's next turn sends.
    turn = model.turns()[-1]
    assert _system(warm[0]) == _system(turn)
    assert [t.name for t in warm[0].tools] == [t.name for t in turn.tools]
    # Warming froze nothing: the chat still holds the block its first turn froze.
    after = isolated_store.get_chat(chat_id)
    assert after is not None
    assert after.notes_session_at == frozen.notes_session_at
    assert after.notes_block == frozen.notes_block
    assert model_usage.in_use(_TAG) == 0


async def test_warm_route_keys_the_chat_system_message(
    client: httpx.AsyncClient,
    isolated_store: ChatStore,
    model: _Recorder,
    idle_queue: BackgroundModelWork,
) -> None:
    """The warm is keyed by the prompt's hash, so two chats with one block share it."""
    project = isolated_store.create_project("Garden")
    isolated_store.add_note(project.id, None, "The tomatoes go in the north bed.")
    one = isolated_store.create_chat(project.id)
    two = isolated_store.create_chat(project.id)

    for chat in (one, two):
        assert (await client.post(f"/v1/chats/{chat.id}/warm")).status_code == 202
    await _until(lambda: len(idle_queue.pending_keys()) == 1)

    [key] = idle_queue.pending_keys()
    assert key.startswith("warm:")
    ctx = main.warm_context(project, one.id)
    assert key == warm_key(*_DEFAULT_ASSEMBLER.build_system(ctx, model=_TAG))
    # Neither chat started a session by being warmed.
    for chat in (one, two):
        stored = isolated_store.get_chat(chat.id)
        assert stored is not None and stored.notes_session_at is None


async def test_note_change_submits_project_warm(
    client: httpx.AsyncClient,
    isolated_store: ChatStore,
    model: _Recorder,
    queue: BackgroundModelWork,
) -> None:
    """Editing or deleting a note warms the block the project's next new chat carries."""
    project = isolated_store.create_project("Garden", instructions="Plan the beds.")
    note = isolated_store.add_note(project.id, None, "The tomatoes go in the north bed.")

    edited = await client.patch(f"/v1/notes/{note.id}", json={"content": "Tomatoes go south."})
    assert edited.status_code == 200
    await _until(lambda: len(model.anchors()) == 2)
    assert '- "Tomatoes go south."' in _system(model.anchors()[0])

    await _turn(client, "what goes where?", project_id=project.id)
    assert _system(model.turns()[-1]) == _system(model.anchors()[0])

    deleted = await client.delete(f"/v1/notes/{note.id}")
    assert deleted.status_code == 204
    await _until(lambda: len(model.anchors()) == 4)
    assert "## Project notes" not in _system(model.anchors()[-1])
    assert _key_of(model.anchors()[-1]) != _key_of(model.anchors()[0])


async def test_a_burst_of_note_edits_warms_once(
    client: httpx.AsyncClient,
    isolated_store: ChatStore,
    model: _Recorder,
    idle_queue: BackgroundModelWork,
) -> None:
    """Edits queued while the worker is parked collapse into one warm of the final block."""
    project = isolated_store.create_project("Garden")
    note = isolated_store.add_note(project.id, None, "one")

    for text in ("two", "three", "four"):
        response = await client.patch(f"/v1/notes/{note.id}", json={"content": text})
        assert response.status_code == 200
    await _until(lambda: len(idle_queue.pending_keys()) == 1)
    assert idle_queue.pending_keys() == [f"warm-project:{project.id}"]

    idle_queue.idle_grace_s = 0.0
    idle_queue.start()
    try:
        await _until(lambda: not idle_queue.pending_keys() and idle_queue.running_key() is None)
    finally:
        await idle_queue.aclose()
    assert len(model.anchors()) == 2
    assert all('- "four"' in _system(r) for r in model.anchors())


async def test_unsharing_a_chat_with_notes_submits_project_warm(
    client: httpx.AsyncClient,
    isolated_store: ChatStore,
    model: _Recorder,
    idle_queue: BackgroundModelWork,
) -> None:
    """Making a chat private drops its notes, which changes the project's block."""
    project = isolated_store.create_project("Garden")
    chat = isolated_store.create_chat(project.id)
    isolated_store.update_chat(chat.id, shared=True, default_project_id=None)
    isolated_store.add_note(project.id, chat.id, "The tomatoes go in the north bed.")

    response = await client.patch(f"/v1/chats/{chat.id}", json={"shared": False})
    assert response.status_code == 200
    await _until(lambda: len(idle_queue.pending_keys()) == 1)

    assert idle_queue.pending_keys() == [f"warm-project:{project.id}"]


async def test_a_failed_warm_hook_read_does_not_fail_a_committed_write(
    client: httpx.AsyncClient,
    isolated_store: ChatStore,
    model: _Recorder,
    idle_queue: BackgroundModelWork,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The warm hook's reads are best-effort: a write that committed still answers success."""
    project = isolated_store.create_project("Garden")
    chat = isolated_store.create_chat(project.id)
    isolated_store.update_chat(chat.id, shared=True, default_project_id=None)
    isolated_store.add_note(project.id, chat.id, "The tomatoes go in the north bed.")
    other = isolated_store.create_chat(project.id)
    calls = {"n": 0}
    real = isolated_store.list_notes

    def flaky(project_id: str, **kwargs: object) -> list:
        calls["n"] += 1
        if calls["n"] % 2 == 0:
            raise RuntimeError("store busy")
        return real(project_id, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(isolated_store, "list_notes", flaky)
    # The read after the write fails.
    unshared = await client.patch(f"/v1/chats/{chat.id}", json={"shared": False})
    assert unshared.status_code == 200
    # The read before the write fails.
    calls["n"] = 1
    deleted = await client.delete(f"/v1/chats/{other.id}")
    assert deleted.status_code == 204

    stored = isolated_store.get_chat(chat.id)
    assert stored is not None and stored.shared is False
    assert isolated_store.get_chat(other.id) is None
    assert idle_queue.pending_keys() == []


async def test_default_chat_warm_uses_default_anchor_key(
    client: httpx.AsyncClient,
    isolated_store: ChatStore,
    model: _Recorder,
    idle_queue: BackgroundModelWork,
) -> None:
    """A chat in the default project warms the default anchor's prompt, under its key."""
    default = main.default_project()
    plain = isolated_store.create_chat(default.id)
    other = isolated_store.create_chat(default.id)
    project = isolated_store.create_project("Garden")
    isolated_store.add_note(project.id, None, "The tomatoes go in the north bed.")
    in_project = isolated_store.create_chat(project.id)

    for chat_id in (plain.id, other.id, in_project.id):
        assert (await client.post(f"/v1/chats/{chat_id}/warm")).status_code == 202
    await _until(lambda: len(idle_queue.pending_keys()) == 2)

    default_key = warm_key(*_DEFAULT_ASSEMBLER.build_system(main._anchor_context(), model=_TAG))
    # The two default chats share the default anchor's key; the project chat has its own.
    assert idle_queue.pending_keys()[0] == default_key
    assert idle_queue.pending_keys()[1] != default_key


async def test_warm_yields_to_live_turn(
    client: httpx.AsyncClient,
    isolated_store: ChatStore,
    model: _Recorder,
    queue: BackgroundModelWork,
) -> None:
    """A live turn cancels a running warm and gives back its lease; the warm reruns after."""
    project = isolated_store.create_project("Garden")
    isolated_store.add_note(project.id, None, "The tomatoes go in the north bed.")
    chat = isolated_store.create_chat(project.id)
    model.gate = asyncio.Event()

    assert (await client.post(f"/v1/chats/{chat.id}/warm")).status_code == 202
    await _until(lambda: len(model.anchors()) == 1)
    key = queue.running_key()
    assert key is not None and key.startswith("warm:")
    assert model_usage.in_use(_TAG) == 1

    queue.turn_started()
    await _until(lambda: queue.running_key() is None)
    assert queue.pending_keys() == [key]
    assert model_usage.in_use(_TAG) == 0, "the cancelled warm gave its lease back"
    await asyncio.sleep(_GRACE * 3)
    assert len(model.anchors()) == 1, "nothing runs while the turn does"

    model.gate.set()
    queue.turn_finished()
    await _until(lambda: len(model.anchors()) == 3)
    await _until(lambda: queue.running_key() is None)
    assert queue.pending_keys() == []
    assert model_usage.in_use(_TAG) == 0


async def test_warm_skips_a_chat_deleted_before_it_ran(
    client: httpx.AsyncClient,
    isolated_store: ChatStore,
    model: _Recorder,
    idle_queue: BackgroundModelWork,
) -> None:
    """A warm whose chat is gone by the time it runs sends nothing."""
    project = isolated_store.create_project("Garden")
    chat = isolated_store.create_chat(project.id)
    assert (await client.post(f"/v1/chats/{chat.id}/warm")).status_code == 202
    await _until(lambda: len(idle_queue.pending_keys()) == 1)
    isolated_store.delete_chat(chat.id)

    idle_queue.start()
    try:
        idle_queue.idle_grace_s = 0.0
        await _until(lambda: not idle_queue.pending_keys() and idle_queue.running_key() is None)
    finally:
        await idle_queue.aclose()
    assert model.requests == []


async def test_a_hung_warm_is_bounded(
    isolated_store: ChatStore, model: _Recorder, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A warm the backend never answers gives up after the anchor bound, and frees the model."""
    monkeypatch.setattr(main, "_ANCHOR_TIMEOUT_S", 0.05)
    model.gate = asyncio.Event()
    project = isolated_store.create_project("Garden")
    held: list[int] = []
    real_anchor = main.anchor_chat_prompt

    async def watched(client: object, tag: str, ctx: object) -> None:
        held.append(model_usage.in_use(tag))
        await real_anchor(client, tag, ctx)  # type: ignore[arg-type]

    monkeypatch.setattr(main, "anchor_chat_prompt", watched)

    await asyncio.wait_for(main._run_warm(project.id, None), 3.0)

    assert len(model.anchors()) == 1
    assert held == [1], "the warm held the model while it ran"
    assert model_usage.in_use(_TAG) == 0


async def test_a_chat_in_no_project_warms_nothing(
    client: httpx.AsyncClient,
    isolated_store: ChatStore,
    model: _Recorder,
    idle_queue: BackgroundModelWork,
) -> None:
    """A chat in no project cannot take a turn (api.md 7.3), so there is no prompt to warm."""
    loose = isolated_store.create_chat(None)

    assert (await client.post(f"/v1/chats/{loose.id}/warm")).status_code == 202
    await asyncio.sleep(0.05)

    assert idle_queue.pending_keys() == []


async def test_warm_after_the_session_gap_matches_the_next_turn(
    client: httpx.AsyncClient,
    isolated_store: ChatStore,
    model: _Recorder,
    queue: BackgroundModelWork,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Past the session gap the warm carries the current notes, as the next turn will."""
    project = isolated_store.create_project("Garden", instructions="Plan the beds.")
    isolated_store.add_note(project.id, None, "The tomatoes go in the north bed.")
    first = await _turn(client, "what goes where?", project_id=project.id)
    chat_id = first.headers["x-sotto-chat-id"]
    isolated_store.add_note(project.id, None, "The basil goes by the door.")
    real = main._wall_clock
    monkeypatch.setattr(main, "_wall_clock", lambda: real() + NOTES_SESSION_GAP_S + 60)

    assert (await client.post(f"/v1/chats/{chat_id}/warm")).status_code == 202
    await _until(lambda: len(model.anchors()) == 2)
    after_warm = isolated_store.get_chat(chat_id)
    assert after_warm is not None and "basil" not in (after_warm.notes_block or "")
    await _turn(client, "and the herbs?", project_id=project.id, chat_id=chat_id)

    warm, turn = model.anchors()[0], model.turns()[-1]
    assert "The basil goes by the door." in _system(warm)
    assert _system(warm) == _system(turn)
    assert [t.name for t in warm.tools] == [t.name for t in turn.tools]
    assert _key_of(warm) == _key_of(turn)


@pytest.mark.parametrize("in_default", [False, True], ids=["project", "default"])
async def test_warm_with_chat_scoped_tool_policy_matches_the_next_turn(
    client: httpx.AsyncClient,
    isolated_store: ChatStore,
    model: _Recorder,
    queue: BackgroundModelWork,
    monkeypatch: pytest.MonkeyPatch,
    in_default: bool,
) -> None:
    """A chat's own tool policy reaches its warm, so the warm keys and sends its tools."""
    isolated_store.set_tool_policy("send_sms", "global", None, True)
    isolated_store.set_tool_policy("set_timer", "global", None, True)
    monkeypatch.setattr(main, "_tool_dispatcher", object())
    if in_default:
        project = main.default_project()
    else:
        project = isolated_store.create_project("Garden")
        isolated_store.add_note(project.id, None, "The tomatoes go in the north bed.")
    chat = isolated_store.create_chat(project.id)
    isolated_store.set_tool_policy("send_sms", "chat", chat.id, False)

    assert (await client.post(f"/v1/chats/{chat.id}/warm")).status_code == 202
    await _until(lambda: len(model.anchors()) == 2)
    await _turn(client, "hi", project_id=project.id, chat_id=chat.id)

    warm, turn = model.anchors()[0], model.turns()[-1]
    assert [t.name for t in turn.tools] == ["set_timer"]
    assert _system(warm) == _system(turn)
    assert [t.name for t in warm.tools] == [t.name for t in turn.tools]
    assert _key_of(warm) == _key_of(turn)
    default_key = warm_key(*_DEFAULT_ASSEMBLER.build_system(main._anchor_context(), model=_TAG))
    assert _key_of(warm) != default_key


# --- the re-anchor after background model work (PR 2 final review, I2) ---------


@pytest.fixture
def no_opened_chat(monkeypatch: pytest.MonkeyPatch) -> None:
    """Start with no chat recorded as opened, whatever another test left behind."""
    monkeypatch.setattr(main, "_recent_chat", None)


def _default_key() -> str:
    """The warm key of the default project's prompt, the one every voice command uses."""
    return warm_key(*_DEFAULT_ASSEMBLER.build_system(main._anchor_context(), model=_TAG))


@pytest.mark.usefixtures("no_opened_chat")
async def test_reanchor_rewarms_the_default_prompt_and_the_chat_opened_last(
    client: httpx.AsyncClient,
    isolated_store: ChatStore,
    model: _Recorder,
    queue: BackgroundModelWork,
) -> None:
    """After an extraction, the default prompt and the open chat's prompt are anchored again."""
    main.default_project()
    project = isolated_store.create_project("Garden", instructions="Plan the beds.")
    isolated_store.add_note(project.id, None, "The tomatoes go in the north bed.")
    chat = isolated_store.create_chat(project.id)
    assert (await client.post(f"/v1/chats/{chat.id}/warm")).status_code == 202
    await _until(lambda: len(model.anchors()) == 2)
    chat_key = _key_of(model.anchors()[0])

    queue.submit(main.REANCHOR_KEY, main._run_reanchor, low_priority=True)
    await _until(lambda: len(model.anchors()) == 6)
    await _until(lambda: not queue.pending_keys() and queue.running_key() is None)

    keys = [_key_of(r) for r in model.anchors()[2:]]
    assert sorted(set(keys)) == sorted({_default_key(), chat_key})
    assert all(keys.count(key) == 2 for key in set(keys))
    assert model_usage.in_use(_TAG) == 0


@pytest.mark.usefixtures("no_opened_chat")
async def test_reanchor_queues_low_priority_warms_keyed_by_prompt(
    client: httpx.AsyncClient,
    isolated_store: ChatStore,
    model: _Recorder,
    idle_queue: BackgroundModelWork,
) -> None:
    """The re-anchor's warms wait behind normal work and dedupe with a chat-open warm."""
    main.default_project()
    project = isolated_store.create_project("Garden")
    isolated_store.add_note(project.id, None, "The tomatoes go in the north bed.")
    chat = isolated_store.create_chat(project.id)
    assert (await client.post(f"/v1/chats/{chat.id}/warm")).status_code == 202
    await _until(lambda: len(idle_queue.pending_keys()) == 1)
    [chat_key] = idle_queue.pending_keys()

    await main._run_reanchor()
    await _until(lambda: len(idle_queue.pending_keys()) == 2)

    # The chat's warm was already waiting at normal priority, so it stays first and
    # is not queued twice; the default prompt's warm waits behind it.
    assert idle_queue.pending_keys() == [chat_key, _default_key()]


@pytest.mark.usefixtures("no_opened_chat")
async def test_reanchor_skips_a_chat_opened_before_the_session_gap(
    client: httpx.AsyncClient,
    isolated_store: ChatStore,
    model: _Recorder,
    idle_queue: BackgroundModelWork,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A chat opened longer ago than a notes session is not the owner's next turn."""
    main.default_project()
    project = isolated_store.create_project("Garden")
    isolated_store.add_note(project.id, None, "The tomatoes go in the north bed.")
    chat = isolated_store.create_chat(project.id)
    assert (await client.post(f"/v1/chats/{chat.id}/warm")).status_code == 202
    await _until(lambda: len(idle_queue.pending_keys()) == 1)
    idle_queue.discard_pending()

    later = time.time() + NOTES_SESSION_GAP_S + 5
    monkeypatch.setattr(main, "_wall_clock", lambda: later)
    await main._run_reanchor()
    await _until(lambda: len(idle_queue.pending_keys()) == 1)
    await asyncio.sleep(0.05)

    assert idle_queue.pending_keys() == [_default_key()]


@pytest.mark.usefixtures("no_opened_chat")
async def test_reanchor_rewarms_a_chat_opened_within_the_session_gap(
    client: httpx.AsyncClient,
    isolated_store: ChatStore,
    model: _Recorder,
    idle_queue: BackgroundModelWork,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A chat opened a little while ago is still likely the next turn, so it is re-warmed."""
    main.default_project()
    project = isolated_store.create_project("Garden")
    isolated_store.add_note(project.id, None, "The tomatoes go in the north bed.")
    chat = isolated_store.create_chat(project.id)
    assert (await client.post(f"/v1/chats/{chat.id}/warm")).status_code == 202
    await _until(lambda: len(idle_queue.pending_keys()) == 1)
    [chat_key] = idle_queue.pending_keys()
    idle_queue.discard_pending()

    later = time.time() + NOTES_SESSION_GAP_S - 60
    monkeypatch.setattr(main, "_wall_clock", lambda: later)
    await main._run_reanchor()
    await _until(lambda: len(idle_queue.pending_keys()) == 2)

    assert idle_queue.pending_keys() == [_default_key(), chat_key]


@pytest.mark.usefixtures("no_opened_chat")
async def test_reanchor_queues_nothing_while_locked(
    isolated_store: ChatStore,
    model: _Recorder,
    idle_queue: BackgroundModelWork,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A locked store cannot be read, so the re-anchor waits for a later job."""
    main.default_project()
    monkeypatch.setattr(main, "_store_locked", lambda: True)

    await main._run_reanchor()
    await asyncio.sleep(0.05)

    assert idle_queue.pending_keys() == []


@pytest.mark.usefixtures("no_opened_chat")
async def test_reanchor_rewarms_the_chat_that_ran_the_last_turn(
    client: httpx.AsyncClient,
    isolated_store: ChatStore,
    model: _Recorder,
    idle_queue: BackgroundModelWork,
) -> None:
    """A chat the owner just talked in is the next turn's likely prompt, opened or not."""
    main.default_project()
    project = isolated_store.create_project("Garden", instructions="Plan the beds.")
    isolated_store.add_note(project.id, None, "The tomatoes go in the north bed.")
    first = await _turn(client, "what goes where?", project_id=project.id)
    chat_id = first.headers["x-sotto-chat-id"]
    stored = isolated_store.get_project(project.id)
    assert stored is not None
    chat_key = warm_key(
        *_DEFAULT_ASSEMBLER.build_system(main.warm_context(stored, chat_id), model=_TAG)
    )
    idle_queue.discard_pending()

    await main._run_reanchor()
    await _until(lambda: len(idle_queue.pending_keys()) == 2)

    assert idle_queue.pending_keys() == [_default_key(), chat_key]
    # The re-warm sends exactly the prompt the chat's next turn sends.
    assert _key_of(model.turns()[-1]) == chat_key


@pytest.mark.usefixtures("no_opened_chat")
async def test_a_turn_in_another_chat_replaces_the_opened_one(
    client: httpx.AsyncClient,
    isolated_store: ChatStore,
    model: _Recorder,
    idle_queue: BackgroundModelWork,
) -> None:
    """Only the chat used last is re-warmed: a later turn elsewhere takes its place."""
    main.default_project()
    project = isolated_store.create_project("Garden")
    isolated_store.add_note(project.id, None, "The tomatoes go in the north bed.")
    opened = isolated_store.create_chat(project.id)
    assert (await client.post(f"/v1/chats/{opened.id}/warm")).status_code == 202
    other = isolated_store.create_project("Kitchen", instructions="Cook.")
    turned = await _turn(client, "what is for dinner?", project_id=other.id)
    turned_id = turned.headers["x-sotto-chat-id"]

    recent = main._recent_chat
    assert recent is not None and recent[0] == turned_id


@pytest.mark.usefixtures("no_opened_chat")
async def test_a_store_false_turn_marks_no_chat(
    client: httpx.AsyncClient,
    isolated_store: ChatStore,
    model: _Recorder,
    idle_queue: BackgroundModelWork,
) -> None:
    """A chatless turn (``store: false``) has no chat to warm again."""
    body = {
        "model": "sotto",
        "store": False,
        "messages": [{"role": "user", "content": "what time is it?"}],
    }
    response = await client.post("/v1/chat/completions", json=body)

    assert response.status_code == 200
    assert main._recent_chat is None


# --- a model switch queues the waiting warms again for the new model -----------

_NEXT_TAG = "warm:next-model"


async def test_a_model_switch_requeues_warms_under_the_new_models_keys(
    client: httpx.AsyncClient,
    isolated_store: ChatStore,
    model: _Recorder,
    idle_queue: BackgroundModelWork,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A warm queued for the old model is queued again under the new model's key.

    The new model has none of the old prompts cached, so dropping the warm would
    leave the opened chat's first turn cold. A low-priority warm keeps its priority.
    The re-anchor (keys computed when it runs) and a project warm (keyed by the
    project) carry no model in their key and stay where they are.
    """
    main.default_project()
    garden = isolated_store.create_project("Garden")
    isolated_store.add_note(garden.id, None, "The tomatoes go in the north bed.")
    opened = isolated_store.create_chat(garden.id)
    kitchen = isolated_store.create_project("Kitchen", instructions="Cook.")
    recent = isolated_store.create_chat(kitchen.id)
    assert (await client.post(f"/v1/chats/{opened.id}/warm")).status_code == 202
    await _until(lambda: len(idle_queue.pending_keys()) == 1)
    [old_opened] = idle_queue.pending_keys()

    async def nothing() -> None:
        return None

    idle_queue.submit(f"warm-project:{garden.id}", nothing)
    idle_queue.submit(main.REANCHOR_KEY, nothing, low_priority=True)
    old_recent = await asyncio.to_thread(main._submit_warm, kitchen, recent.id, low_priority=True)
    assert idle_queue.pending_keys() == [
        old_opened,
        f"warm-project:{garden.id}",
        main.REANCHOR_KEY,
        old_recent,
    ]

    # The switch is saved: the model in use is now one whose prompt differs.
    notes = {_NEXT_TAG: "Keep replies short."}
    monkeypatch.setattr(_DEFAULT_ASSEMBLER, "_notes_for", notes.get)
    monkeypatch.setenv("SOTTO_MODEL", _NEXT_TAG)
    requeued = await main.requeue_warms_for_switch()

    new_opened = warm_key(
        *_DEFAULT_ASSEMBLER.build_system(main.warm_context(garden, opened.id), model=_NEXT_TAG)
    )
    new_recent = warm_key(
        *_DEFAULT_ASSEMBLER.build_system(main.warm_context(kitchen, recent.id), model=_NEXT_TAG)
    )
    assert new_opened != old_opened
    assert new_recent != old_recent
    assert requeued == [new_opened, new_recent]
    assert idle_queue.pending_keys() == [
        f"warm-project:{garden.id}",
        new_opened,
        main.REANCHOR_KEY,
        new_recent,
    ]


@pytest.mark.usefixtures("isolated_store")
async def test_a_model_switch_does_not_requeue_the_prompt_it_anchors(
    model: _Recorder,
    idle_queue: BackgroundModelWork,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The default project's new-chat prompt is anchored by the switch itself."""
    default = main.default_project()
    await asyncio.to_thread(main._submit_warm, default, None, low_priority=True)
    await _until(lambda: len(idle_queue.pending_keys()) == 1)

    monkeypatch.setenv("SOTTO_MODEL", _NEXT_TAG)
    requeued = await main.requeue_warms_for_switch()
    await asyncio.sleep(0.05)

    assert requeued == []
    assert idle_queue.pending_keys() == []
