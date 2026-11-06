# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Tests for a project's notes block in the system message (agent-loop.md section 7).

Every chat in a project, shared or private, carries the project's notes as one
``## Project notes`` block right after the project instructions. A chat keeps the
block it started its session with, so a note written mid-session never changes an
open chat's system message (the prompt cache, section 7.3); a session ends after
30 minutes with no turn, and the next turn takes the current notes. The block is
frozen on the chat row, so a restart does not change it mid-session. These drive the
real completion route on both store backends with a scripted model.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest

from notes_block import notes_block
from orchestrator.chat_organization import NOTES_SESSION_GAP_S
from orchestrator.chat_titles import is_title_request
from orchestrator.main import app, get_model_client
from orchestrator.model.testing import ScriptedModelClient, ScriptedStep
from orchestrator.model.types import ModelRequest
from orchestrator.store import ChatStore

pytestmark = pytest.mark.usefixtures("isolated_memory_store")

_T0 = 1_800_000_000.0


class _Clock:
    """A wall clock the test moves by hand."""

    def __init__(self) -> None:
        self.now = _T0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> _Clock:
    """Drive the turn path's wall clock (session gaps and recorded activity)."""
    fake = _Clock()
    monkeypatch.setattr("orchestrator.main._wall_clock", fake)
    return fake


@pytest.fixture
def requests() -> Iterator[list[ModelRequest]]:
    """Answer every model call and record the turn requests (not the title calls)."""
    seen: list[ModelRequest] = []

    def answer(request: ModelRequest) -> ScriptedStep:
        if not is_title_request(request):
            seen.append(request)
        return ScriptedStep(text="Noted.")

    app.dependency_overrides[get_model_client] = lambda: ScriptedModelClient(matcher=answer)
    yield seen
    app.dependency_overrides.pop(get_model_client, None)


async def _turn(
    client: httpx.AsyncClient,
    messages: list[str],
    *,
    project_id: str | None = None,
    chat_id: str | None = None,
) -> httpx.Response:
    """Send one buffered turn whose history alternates user and assistant messages.

    Arguments:
        client: The ASGI-backed HTTP client.
        messages: The history, starting and ending with a user message.
        project_id: The project to route to, or None for the default.
        chat_id: The chat to continue, or None to start one.

    Returns:
        The response.
    """
    headers: dict[str, str] = {}
    if project_id is not None:
        headers["X-Sotto-Project-Id"] = project_id
    if chat_id is not None:
        headers["X-Sotto-Chat-Id"] = chat_id
    body = {
        "model": "sotto",
        "messages": [
            {"role": "user" if index % 2 == 0 else "assistant", "content": text}
            for index, text in enumerate(messages)
        ],
    }
    response = await client.post("/v1/chat/completions", json=body, headers=headers)
    assert response.status_code == 200, response.text
    return response


def _system(request: ModelRequest) -> str:
    """The system message text of a recorded turn request."""
    assert request.messages[0].role == "system"
    return request.messages[0].content or ""


async def test_session_keeps_block_when_notes_change_midsession(
    client: httpx.AsyncClient,
    isolated_store: ChatStore,
    clock: _Clock,
    requests: list[ModelRequest],
) -> None:
    """Two turns five minutes apart, around a new note, send the same system message."""
    project = isolated_store.create_project("Garden", instructions="Plan the beds.")
    isolated_store.add_note(project.id, None, "The tomatoes go in the north bed.")
    first = await _turn(client, ["what goes where?"], project_id=project.id)
    chat_id = first.headers["x-sotto-chat-id"]

    isolated_store.add_note(project.id, None, "Basil next to the tomatoes.")
    clock.now += 5 * 60
    await _turn(
        client,
        ["what goes where?", "Noted.", "and the basil?"],
        project_id=project.id,
        chat_id=chat_id,
    )

    assert len(requests) == 2
    assert _system(requests[1]) == _system(requests[0])
    assert '- "The tomatoes go in the north bed."' in _system(requests[0])
    assert "Basil" not in _system(requests[1])


async def test_new_session_after_30_minutes_takes_current_notes(
    client: httpx.AsyncClient,
    isolated_store: ChatStore,
    clock: _Clock,
    requests: list[ModelRequest],
) -> None:
    """A turn after a quiet half hour starts a new session with the current notes."""
    project = isolated_store.create_project("Garden")
    isolated_store.add_note(project.id, None, "The tomatoes go in the north bed.")
    first = await _turn(client, ["what goes where?"], project_id=project.id)
    chat_id = first.headers["x-sotto-chat-id"]

    isolated_store.add_note(project.id, None, "Basil next to the tomatoes.")
    clock.now += NOTES_SESSION_GAP_S + 1
    await _turn(
        client,
        ["what goes where?", "Noted.", "and the basil?"],
        project_id=project.id,
        chat_id=chat_id,
    )

    assert _system(requests[1]).endswith(
        notes_block("The tomatoes go in the north bed.", "Basil next to the tomatoes.")
    )
    chat = isolated_store.get_chat(chat_id)
    assert chat is not None
    assert chat.notes_session_at == clock.now


async def test_session_gap_is_measured_from_the_last_turn(
    client: httpx.AsyncClient,
    isolated_store: ChatStore,
    clock: _Clock,
    requests: list[ModelRequest],
) -> None:
    """A chat in steady use keeps its session past 30 minutes from its start."""
    project = isolated_store.create_project("Garden")
    isolated_store.add_note(project.id, None, "The tomatoes go in the north bed.")
    first = await _turn(client, ["one"], project_id=project.id)
    chat_id = first.headers["x-sotto-chat-id"]
    isolated_store.add_note(project.id, None, "Basil next to the tomatoes.")

    history = ["one"]
    for step in range(3):
        clock.now += 20 * 60
        history = [*history, "Noted.", f"turn {step}"]
        await _turn(client, history, project_id=project.id, chat_id=chat_id)

    assert {_system(request) for request in requests} == {_system(requests[0])}


async def test_private_and_shared_chats_both_get_notes(
    client: httpx.AsyncClient,
    isolated_store: ChatStore,
    clock: _Clock,
    requests: list[ModelRequest],
) -> None:
    """The notes are the project's: a private chat reads them as a shared one does."""
    project = isolated_store.create_project("Garden")
    isolated_store.add_note(project.id, None, "The tomatoes go in the north bed.")
    shared = isolated_store.create_chat(project.id, "Shared")
    isolated_store.update_chat(shared.id, shared=True, default_project_id=None)
    private = isolated_store.create_chat(project.id, "Private")

    await _turn(client, ["hello"], project_id=project.id, chat_id=shared.id)
    await _turn(client, ["hello"], project_id=project.id, chat_id=private.id)

    for request in requests:
        assert notes_block("The tomatoes go in the north bed.") in _system(request)


async def test_default_project_chat_has_no_notes_section(
    client: httpx.AsyncClient,
    isolated_store: ChatStore,
    clock: _Clock,
    requests: list[ModelRequest],
) -> None:
    """A chat in the default project is in no project, so it carries no notes."""
    first = await _turn(client, ["hello"])
    chat_id = first.headers["x-sotto-chat-id"]
    chat = isolated_store.get_chat(chat_id)
    assert chat is not None and chat.project_id is not None
    isolated_store.add_note(chat.project_id, None, "Never shown.")

    await _turn(client, ["hello", "Noted.", "again"], chat_id=chat_id)

    for request in requests:
        assert "## Project notes" not in _system(request)
        assert "Never shown." not in _system(request)
    after = isolated_store.get_chat(chat_id)
    assert after is not None
    assert after.notes_session_at is None


async def test_project_without_notes_has_no_notes_section(
    client: httpx.AsyncClient,
    isolated_store: ChatStore,
    clock: _Clock,
    requests: list[ModelRequest],
) -> None:
    """A project with no live note adds nothing to the system message."""
    project = isolated_store.create_project("Garden", instructions="Plan the beds.")

    await _turn(client, ["hello"], project_id=project.id)

    assert _system(requests[0]).endswith("## Project instructions\nPlan the beds.")


async def test_stateless_turn_reads_notes_without_freezing_them(
    client: httpx.AsyncClient,
    isolated_store: ChatStore,
    clock: _Clock,
    requests: list[ModelRequest],
) -> None:
    """A ``store: false`` turn records nothing, so it starts no session on its chat."""
    project = isolated_store.create_project("Garden")
    isolated_store.add_note(project.id, None, "The tomatoes go in the north bed.")
    chat = isolated_store.create_chat(project.id, "Beds")

    response = await client.post(
        "/v1/chat/completions",
        json={"model": "sotto", "store": False, "messages": [{"role": "user", "content": "hi"}]},
        headers={"X-Sotto-Project-Id": project.id, "X-Sotto-Chat-Id": chat.id},
    )

    assert response.status_code == 200
    assert '- "The tomatoes go in the north bed."' in _system(requests[0])
    after = isolated_store.get_chat(chat.id)
    assert after is not None
    assert after.notes_session_at is None
    assert after.notes_block is None


async def test_frozen_block_survives_restart(
    client: httpx.AsyncClient,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    clock: _Clock,
    requests: list[ModelRequest],
) -> None:
    """A store rebuilt from the same SQLite file keeps the chat's frozen block."""
    from orchestrator.sql_store import build_store

    url = f"sqlite+pysqlite:///{tmp_path / 'notes.db'}"
    before = build_store(url)
    monkeypatch.setattr("orchestrator.main.store", before)
    monkeypatch.setattr("orchestrator.main._default_project_id", None)
    project = before.create_project("Garden")
    before.add_note(project.id, None, "The tomatoes go in the north bed.")
    first = await _turn(client, ["what goes where?"], project_id=project.id)
    chat_id = first.headers["x-sotto-chat-id"]
    frozen = before.get_chat(chat_id)
    assert frozen is not None and frozen.notes_block is not None
    before.add_note(project.id, None, "Basil next to the tomatoes.")

    after = build_store(url)
    monkeypatch.setattr("orchestrator.main.store", after)
    monkeypatch.setattr("orchestrator.main._default_project_id", None)
    reread = after.get_chat(chat_id)
    assert reread is not None
    assert reread.notes_block == frozen.notes_block
    clock.now += 10 * 60
    await _turn(
        client,
        ["what goes where?", "Noted.", "and the basil?"],
        project_id=project.id,
        chat_id=chat_id,
    )

    assert _system(requests[1]) == _system(requests[0])


async def test_frozen_block_round_trips_under_encryption(
    client: httpx.AsyncClient,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    clock: _Clock,
    requests: list[ModelRequest],
) -> None:
    """With store encryption on, the block is sealed on disk, opens again on read, and
    the system message carries the notes on both turns of the session."""
    from orchestrator import crypto
    from orchestrator.sql_store import build_store

    crypto.configure(enabled=True)
    crypto.unlock(bytes(range(32)))
    try:
        url = f"sqlite+pysqlite:///{tmp_path / 'sealed.db'}"
        sealed = build_store(url)
        monkeypatch.setattr("orchestrator.main.store", sealed)
        monkeypatch.setattr("orchestrator.main._default_project_id", None)
        project = sealed.create_project("Garden")
        sealed.add_note(project.id, None, "The tomatoes go in the north bed.")
        first = await _turn(client, ["what goes where?"], project_id=project.id)
        chat_id = first.headers["x-sotto-chat-id"]
        clock.now += 5 * 60
        await _turn(
            client,
            ["what goes where?", "Noted.", "and the basil?"],
            project_id=project.id,
            chat_id=chat_id,
        )

        block = notes_block("The tomatoes go in the north bed.")
        reread = build_store(url).get_chat(chat_id)
        assert reread is not None
        assert reread.notes_block == block
        assert _system(requests[0]).endswith(block)
        assert _system(requests[1]) == _system(requests[0])
        on_disk = b"".join(path.read_bytes() for path in tmp_path.glob("sealed.db*"))
        assert b"north bed" not in on_disk
    finally:
        crypto.reset_for_test()
