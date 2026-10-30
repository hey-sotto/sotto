# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Tests for titling a new chat from its first message (#396).

A completion turn that creates a chat titles it at once from the first words of the
user's message, then asks the same model for a short title once the reply is done
and swaps it in, unless the owner renamed the chat meanwhile. These cover the pure
helpers (the fallback and the cleanup of the model's answer), the post-reply hook in
the SSE adapter, and the whole path through the app on both response forms.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Callable, Iterator
from pathlib import Path

import httpx
import pytest

from orchestrator import chat_titles, main
from orchestrator.main import app, get_model_client
from orchestrator.model.testing import ScriptedModelClient, ScriptedStep
from orchestrator.model.types import AssistantTextDelta, ModelEvent, ModelRequest, TurnCompleted
from orchestrator.model_prefs import ModelPrefs
from orchestrator.model_usage import model_usage
from orchestrator.schemas import Usage
from orchestrator.sse import DONE_SENTINEL, sse_chat_stream
from orchestrator.store import InMemoryChatStore, Message

_TAG = "titles:model"
_REPLY = "Lisbon is lovely in May. Pack light layers."
_FIRST = "Help me plan a\n  weekend   trip to Lisbon in May please"
_FALLBACK = "Help me plan a weekend trip"


class _TitleClient(ScriptedModelClient):
    """A scripted client that answers the reply and the title call differently.

    Attributes:
        title_text: What the title call answers.
        on_title: An optional async hook run when the title call arrives, before it
            answers (to rename the chat meanwhile, or to hang past the timeout).
        title_requests: The title calls received.
        title_holds: The live holds on the model at each title call.
        reply_text: What the reply call answers.
    """

    def __init__(self) -> None:
        super().__init__(matcher=self._answer)
        self.title_text = '"Lisbon Weekend Trip."'
        self.reply_text = _REPLY
        self.on_title: Callable[[], object] | None = None
        self.title_requests: list[ModelRequest] = []
        self.title_holds: list[int] = []

    def _answer(self, request: ModelRequest) -> ScriptedStep:
        if chat_titles.is_title_request(request):
            return ScriptedStep(text=self.title_text)
        return ScriptedStep(text=self.reply_text)

    async def stream(self, request: ModelRequest) -> AsyncIterator[ModelEvent]:
        """Run the title hook on a title call, then answer as scripted.

        Arguments:
            request: The model request.

        Yields:
            The scripted events.
        """
        if chat_titles.is_title_request(request):
            self.title_requests.append(request)
            self.title_holds.append(model_usage.in_use(request.model))
            if self.on_title is not None:
                result = self.on_title()
                if asyncio.iscoroutine(result):
                    await result
        async for event in super().stream(request):
            yield event


@pytest.fixture
def store(monkeypatch: pytest.MonkeyPatch) -> InMemoryChatStore:
    """Give every test its own empty chat store."""
    fresh = InMemoryChatStore()
    monkeypatch.setattr("orchestrator.main.store", fresh)
    monkeypatch.setattr("orchestrator.main._default_project_id", None)
    return fresh


@pytest.fixture
def model(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, store: InMemoryChatStore
) -> Iterator[_TitleClient]:
    """Run every turn on ``_TAG`` against a title-aware scripted client."""
    monkeypatch.setattr(main, "model_prefs", ModelPrefs(tmp_path / "prefs.json"))
    monkeypatch.setenv("SOTTO_MODEL", _TAG)
    client = _TitleClient()
    app.dependency_overrides[get_model_client] = lambda: client
    yield client
    app.dependency_overrides.pop(get_model_client, None)


@pytest.fixture
async def http() -> AsyncIterator[httpx.AsyncClient]:
    """Yield an ASGI-backed HTTP client bound to the app."""
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as ac:
        yield ac


async def _turn(
    http: httpx.AsyncClient,
    content: str = _FIRST,
    *,
    stream: bool,
    extra: dict[str, object] | None = None,
    headers: dict[str, str] | None = None,
) -> httpx.Response:
    """Post one completion turn.

    Arguments:
        http: The app client.
        content: The user message.
        stream: Whether to stream the reply.
        extra: Extra body fields.
        headers: Extra request headers.

    Returns:
        The response, fully read.
    """
    body: dict[str, object] = {
        "model": "sotto",
        "stream": stream,
        "messages": [{"role": "user", "content": content}],
    }
    body.update(extra or {})
    return await http.post("/v1/chat/completions", json=body, headers=headers or {})


async def _new_chat(http: httpx.AsyncClient, title: str | None = None) -> dict[str, object]:
    """Create a chat through ``POST /v1/chats``, as the phone's New chat does.

    The chat is made inside a fresh project, and a turn names both ids (api.md 7.3).

    Arguments:
        http: The app client.
        title: The title to create it with, or None for an untitled chat.

    Returns:
        The routing fields a turn on that chat sends: its ``chat_id`` and
        ``project_id``.
    """
    project = await http.post("/v1/projects", json={"name": "Trips"})
    assert project.status_code == 201, project.text
    project_id = project.json()["id"]
    created = await http.post("/v1/chats", json={"title": title, "project_id": project_id})
    assert created.status_code == 201, created.text
    return {"chat_id": created.json()["id"], "project_id": project_id}


def _title(store: InMemoryChatStore, chat_id: str) -> str | None:
    chat = store.get_chat(chat_id)
    assert chat is not None
    return chat.title


# --- the pure helpers -------------------------------------------------------


def test_fallback_title_takes_the_first_words_with_whitespace_collapsed() -> None:
    """The stand-in is the first six words, newlines and runs of spaces collapsed."""
    assert chat_titles.fallback_title(_FIRST) == _FALLBACK


def test_fallback_title_keeps_a_short_message_whole() -> None:
    """A message shorter than the word budget is the title as it stands."""
    assert chat_titles.fallback_title("  what time is it  ") == "what time is it"


def test_fallback_title_is_capped_well_under_the_title_limit() -> None:
    """A run of very long words is cut so the stand-in stays short."""
    title = chat_titles.fallback_title("x" * 500)
    assert title is not None
    assert len(title) <= chat_titles.MAX_FALLBACK_CHARS
    assert chat_titles.MAX_FALLBACK_CHARS < 200


def test_fallback_title_of_a_blank_message_is_none() -> None:
    """A message with no words has no stand-in."""
    assert chat_titles.fallback_title(" \n\t ") is None


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("Lisbon Weekend Trip", "Lisbon Weekend Trip"),
        ('"Lisbon Weekend Trip."', "Lisbon Weekend Trip"),
        ("  'Packing for Lisbon!'  \n", "Packing for Lisbon"),
        ("Title: Lisbon trip", "Lisbon trip"),
        ("**Lisbon trip**", "Lisbon trip"),
        ("\n\nLisbon trip\nThis title covers the trip.", "Lisbon trip"),
        ("“Lisbon trip”", "Lisbon trip"),
        ("# Learning C#", "Learning C#"),
        ("**Title:** Lisbon trip", "Lisbon trip"),
        # A lead-in line is not the title; the line after it is.
        ("Here is a title:\n\nLisbon Weekend Trip", "Lisbon Weekend Trip"),
        ("Sure! Here's a title:\n**Lisbon Trip**", "Lisbon Trip"),
        ("Title:\nLisbon trip", "Lisbon trip"),
        # Emphasis inside the title and list markers in front of it are markup.
        ("**Lisbon** weekend trip", "Lisbon weekend trip"),
        ("- Lisbon trip", "Lisbon trip"),
        ("1. Lisbon trip", "Lisbon trip"),
        # A reasoning block some models emit in their content is not the title.
        ("<think>The user wants a title.</think>\nLisbon trip", "Lisbon trip"),
        # Non-English titles are kept as they are.
        ("Viagem a Lisboa", "Viagem a Lisboa"),
        (
            "\u91cc\u65af\u672c\u5468\u672b\u65c5\u884c",
            "\u91cc\u65af\u672c\u5468\u672b\u65c5\u884c",
        ),
    ],
)
def test_clean_title_strips_quotes_markup_and_trailing_punctuation(raw: str, expected: str) -> None:
    """The model's answer is trimmed to the bare title."""
    assert chat_titles.clean_title(raw) == expected


@pytest.mark.parametrize(
    "raw",
    [
        "",
        "   ",
        '""',
        "...",
        "One two three four five six",
        "x" * 80,
        # A lead-in with no title after it.
        "Here is a title:",
        # A refusal or apology is not a title, however short.
        "I can't help with that.",
        "I'm sorry, I cannot.",
        "Sorry, I can't do that",
        "As an AI, I cannot",
        # Reasoning that never closed inside the token cap has no title in it.
        "<think>\nThe user wants",
        "<think>ok</think>",
    ],
)
def test_clean_title_rejects_empty_and_overlong_answers(raw: str) -> None:
    """An empty answer, or one over five words or the length cap, is refused."""
    assert chat_titles.clean_title(raw) is None


async def test_generate_title_asks_for_a_short_cool_answer() -> None:
    """The title call is brief and low-temperature, on the model it is given."""
    client = _TitleClient()
    title = await chat_titles.generate_title(client, model=_TAG, first_message=_FIRST, reply=_REPLY)
    assert title == "Lisbon Weekend Trip"
    (request,) = client.title_requests
    assert request.model == _TAG
    assert request.temperature <= 0.3
    assert request.max_tokens is not None
    assert request.max_tokens <= 32
    assert request.tools == []
    assert "Lisbon in May" in (request.messages[1].content or "")


# --- the post-reply hook in the SSE adapter ---------------------------------


async def _events() -> AsyncIterator[object]:
    yield AssistantTextDelta("hi")
    yield TurnCompleted("stop", Usage())


async def test_after_reply_runs_after_the_finish_chunk_and_before_done() -> None:
    """The post-reply hook runs once the finish chunk is out, and [DONE] waits for it."""
    sent: list[str] = []
    seen_at_hook: list[str] = []

    async def after_reply(text: str) -> None:
        assert text == "hi"
        seen_at_hook.extend(sent)

    async for chunk in sse_chat_stream(
        _events(),  # type: ignore[arg-type]
        completion_id="chatcmpl-t",
        created=1,
        model="m",
        after_reply=after_reply,
    ):
        sent.append(chunk)

    assert sent[-1] == DONE_SENTINEL
    assert DONE_SENTINEL not in seen_at_hook
    assert any('"finish_reason":"stop"' in c for c in seen_at_hook)


async def test_after_reply_failure_still_closes_with_done() -> None:
    """A post-reply hook that raises never suppresses [DONE]."""

    async def after_reply(_text: str) -> None:
        raise RuntimeError("title blew up")

    chunks = [
        c
        async for c in sse_chat_stream(
            _events(),  # type: ignore[arg-type]
            completion_id="chatcmpl-t",
            created=1,
            model="m",
            after_reply=after_reply,
        )
    ]
    assert chunks[-1] == DONE_SENTINEL


async def test_after_reply_is_skipped_on_a_failed_turn() -> None:
    """A turn that failed mid-generation gets no post-reply work."""
    called = False

    async def after_reply(_text: str) -> None:
        nonlocal called
        called = True

    async def failed() -> AsyncIterator[object]:
        yield AssistantTextDelta("part")
        yield TurnCompleted("error", Usage())

    chunks = [
        c
        async for c in sse_chat_stream(
            failed(),  # type: ignore[arg-type]
            completion_id="chatcmpl-t",
            created=1,
            model="m",
            after_reply=after_reply,
        )
    ]
    assert called is False
    assert DONE_SENTINEL not in chunks


# --- the whole path through the app -----------------------------------------


@pytest.mark.parametrize("stream", [False, True])
async def test_a_new_chat_gets_the_model_title(
    model: _TitleClient, store: InMemoryChatStore, http: httpx.AsyncClient, stream: bool
) -> None:
    """The model's cleaned title replaces the stand-in once the reply is done."""
    response = await _turn(http, stream=stream)

    assert response.status_code == 200
    chat_id = response.headers["X-Sotto-Chat-Id"]
    assert _title(store, chat_id) == "Lisbon Weekend Trip"
    (request,) = model.title_requests
    assert request.model == _TAG
    assert _FIRST in (request.messages[1].content or "")


@pytest.mark.parametrize("stream", [False, True])
async def test_the_fallback_title_is_set_when_the_chat_is_created(
    model: _TitleClient, store: InMemoryChatStore, http: httpx.AsyncClient, stream: bool
) -> None:
    """The stand-in is already the chat's title before the reply starts."""
    titles_during_reply: list[str | None] = []
    original = model._answer

    def answer(request: ModelRequest) -> ScriptedStep:
        if not chat_titles.is_title_request(request):
            chats = store.list_chats().items
            titles_during_reply.extend(c.title for c in chats)
        return original(request)

    model._matcher = answer
    response = await _turn(http, stream=stream)

    assert response.status_code == 200
    assert titles_during_reply == [_FALLBACK]


@pytest.mark.parametrize("stream", [False, True])
async def test_a_rename_before_the_title_lands_is_kept(
    model: _TitleClient, store: InMemoryChatStore, http: httpx.AsyncClient, stream: bool
) -> None:
    """A manual rename made while the title is generated always wins."""

    def rename() -> None:
        (chat,) = store.list_chats().items
        store.rename_chat(chat.id, "My own name")

    model.on_title = rename
    response = await _turn(http, stream=stream)

    assert response.status_code == 200
    assert _title(store, response.headers["X-Sotto-Chat-Id"]) == "My own name"


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("renamed_to", [_FALLBACK, None])
async def test_a_rename_to_the_stand_in_or_a_clear_during_the_title_call_is_kept(
    model: _TitleClient,
    store: InMemoryChatStore,
    http: httpx.AsyncClient,
    stream: bool,
    renamed_to: str | None,
) -> None:
    """A PATCH made while the title is generated wins even when it equals the stand-in.

    The stored title then still reads as the stand-in, so only the in-process record
    of the pending title can tell the rename happened.
    """

    async def rename() -> None:
        (chat,) = store.list_chats().items
        patched = await http.patch(f"/v1/chats/{chat.id}", json={"title": renamed_to})
        assert patched.status_code == 200, patched.text

    model.on_title = rename
    response = await _turn(http, stream=stream)

    assert response.status_code == 200
    assert _title(store, response.headers["X-Sotto-Chat-Id"]) == renamed_to
    assert chat_titles.pending_titles.pending() == set()


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("outcome", ["titled", "title_failed", "turn_failed"])
async def test_a_pending_title_is_forgotten_when_the_turn_ends(
    model: _TitleClient,
    store: InMemoryChatStore,
    http: httpx.AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
    stream: bool,
    outcome: str,
) -> None:
    """The in-process record of a pending title never outlives its turn."""
    if outcome == "title_failed":

        def boom() -> None:
            raise RuntimeError("model fell over")

        model.on_title = boom
    elif outcome == "turn_failed":
        original = model._answer

        def fail_reply(request: ModelRequest) -> ScriptedStep:
            if chat_titles.is_title_request(request):
                return original(request)
            return ScriptedStep(text="", finish_reason="error")

        model._matcher = fail_reply

    response = await _turn(http, stream=stream)

    assert response.status_code == (502 if outcome == "turn_failed" and not stream else 200)
    assert chat_titles.pending_titles.pending() == set()


def test_pending_titles_mark_only_a_pending_chat() -> None:
    """A rename marks a chat only while its title is pending, and ending twice is safe."""
    pending = chat_titles.PendingTitles()
    pending.mark_renamed("other")
    entry = pending.begin("c1")
    assert entry.renamed is False
    pending.mark_renamed("c1")
    assert entry.renamed is True
    entry.end()
    entry.end()
    assert pending.pending() == set()
    pending.mark_renamed("c1")
    assert pending.begin("c1").renamed is False


@pytest.mark.parametrize("stream", [False, True])
async def test_a_stateless_turn_creates_no_chat_and_no_title(
    model: _TitleClient, store: InMemoryChatStore, http: httpx.AsyncClient, stream: bool
) -> None:
    """A store:false turn never mints a chat, so there is nothing to title."""
    response = await _turn(http, stream=stream, extra={"store": False})

    assert response.status_code == 200
    assert store.list_chats().items == []
    assert model.title_requests == []


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("failure", ["raises", "unusable", "hangs"])
async def test_a_failed_title_keeps_the_fallback_and_the_turn_succeeds(
    model: _TitleClient,
    store: InMemoryChatStore,
    http: httpx.AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
    stream: bool,
    failure: str,
) -> None:
    """A title call that errors, answers nothing usable, or hangs keeps the stand-in."""
    monkeypatch.setattr(main, "_TITLE_TIMEOUT_SECONDS", 0.05)
    if failure == "raises":

        def boom() -> None:
            raise RuntimeError("model fell over")

        model.on_title = boom
    elif failure == "unusable":
        model.title_text = "This is far too long to be a title at all"
    else:

        async def hang() -> None:
            await asyncio.sleep(10)

        model.on_title = hang

    response = await _turn(http, stream=stream)

    assert response.status_code == 200
    if stream:
        assert response.text.endswith(DONE_SENTINEL)
        assert _REPLY.split()[0] in response.text
    else:
        assert response.json()["choices"][0]["message"]["content"] == _REPLY
    assert _title(store, response.headers["X-Sotto-Chat-Id"]) == _FALLBACK
    assert model_usage.in_use(_TAG) == 0


@pytest.mark.parametrize("stream", [False, True])
async def test_only_the_first_turn_titles_the_chat(
    model: _TitleClient, store: InMemoryChatStore, http: httpx.AsyncClient, stream: bool
) -> None:
    """A later turn in the same chat never retitles it."""
    first = await _turn(http, stream=stream)
    chat_id = first.headers["X-Sotto-Chat-Id"]
    store.rename_chat(chat_id, _FALLBACK)  # even a title equal to a stand-in stays put

    second = await _turn(
        http, "Something else entirely now", stream=stream, extra={"chat_id": chat_id}
    )

    assert second.status_code == 200
    assert len(model.title_requests) == 1
    assert _title(store, chat_id) == _FALLBACK


@pytest.mark.parametrize("stream", [False, True])
async def test_the_first_turn_of_an_empty_untitled_chat_titles_it(
    model: _TitleClient, store: InMemoryChatStore, http: httpx.AsyncClient, stream: bool
) -> None:
    """A chat made through POST /v1/chats with no title is titled by its first turn.

    That is how the phone's New chat starts, so its first message titles it just as a
    chat the turn creates is titled (the issue's "set once, on the first stored
    message").
    """
    routing = await _new_chat(http)
    chat_id = str(routing["chat_id"])

    response = await _turn(http, stream=stream, extra=routing)

    assert response.status_code == 200
    assert _title(store, chat_id) == "Lisbon Weekend Trip"
    assert len(model.title_requests) == 1


@pytest.mark.parametrize("stream", [False, True])
async def test_the_stand_in_titles_an_empty_untitled_chat_during_its_first_reply(
    model: _TitleClient, store: InMemoryChatStore, http: httpx.AsyncClient, stream: bool
) -> None:
    """The stand-in lands on an existing empty chat before the reply, as on a new one."""
    routing = await _new_chat(http)
    chat_id = str(routing["chat_id"])
    titles_during_reply: list[str | None] = []
    original = model._answer

    def answer(request: ModelRequest) -> ScriptedStep:
        if not chat_titles.is_title_request(request):
            titles_during_reply.append(_title(store, chat_id))
        return original(request)

    model._matcher = answer
    response = await _turn(http, stream=stream, extra=routing)

    assert response.status_code == 200
    assert titles_during_reply == [_FALLBACK]


@pytest.mark.parametrize("stream", [False, True])
async def test_a_chat_created_with_a_title_keeps_it(
    model: _TitleClient, store: InMemoryChatStore, http: httpx.AsyncClient, stream: bool
) -> None:
    """A title the owner gave at creation is never replaced by the auto-title."""
    routing = await _new_chat(http, title="Mine")
    chat_id = str(routing["chat_id"])

    response = await _turn(http, stream=stream, extra=routing)

    assert response.status_code == 200
    assert _title(store, chat_id) == "Mine"
    assert model.title_requests == []


@pytest.mark.parametrize("stream", [False, True])
async def test_an_untitled_chat_with_history_is_not_titled(
    model: _TitleClient, store: InMemoryChatStore, http: httpx.AsyncClient, stream: bool
) -> None:
    """A chat cleared of its title after it had turns stays untitled.

    Only the turn that stores a chat's first message titles it.
    """
    routing = await _new_chat(http)
    chat_id = str(routing["chat_id"])
    store.append_message(chat_id, Message(role="user", content="An earlier turn"))

    response = await _turn(http, stream=stream, extra=routing)

    assert response.status_code == 200
    assert _title(store, chat_id) is None
    assert model.title_requests == []


@pytest.mark.parametrize("stream", [False, True])
async def test_a_stateless_turn_on_an_empty_chat_does_not_title_it(
    model: _TitleClient, store: InMemoryChatStore, http: httpx.AsyncClient, stream: bool
) -> None:
    """store:false records nothing, the title included, even against a named chat."""
    routing = await _new_chat(http)
    chat_id = str(routing["chat_id"])

    response = await _turn(http, stream=stream, extra={**routing, "store": False})

    assert response.status_code == 200
    assert _title(store, chat_id) is None
    assert model.title_requests == []


async def test_a_voice_turn_titles_its_new_chat(
    model: _TitleClient, store: InMemoryChatStore, http: httpx.AsyncClient
) -> None:
    """The phone's voice mode (a completion with X-Sotto-Voice) titles a new chat too."""
    response = await _turn(http, stream=True, headers={"X-Sotto-Voice": "1"})

    assert response.status_code == 200
    assert _title(store, response.headers["X-Sotto-Chat-Id"]) == "Lisbon Weekend Trip"


@pytest.mark.parametrize("stream", [False, True])
async def test_the_title_call_holds_the_model(
    model: _TitleClient, store: InMemoryChatStore, http: httpx.AsyncClient, stream: bool
) -> None:
    """The title call runs under the turn's hold, which ends once it is done."""
    response = await _turn(http, stream=stream)

    assert response.status_code == 200
    assert model.title_holds == [1]
    assert model_usage.in_use(_TAG) == 0


async def test_the_streamed_title_lands_before_done(
    model: _TitleClient, store: InMemoryChatStore, http: httpx.AsyncClient
) -> None:
    """By the time a client reads [DONE], the chat already carries the model title.

    The listing a client re-reads when the turn ends therefore shows the real title.
    """
    seen_at_done: list[str | None] = []
    async with http.stream(
        "POST",
        "/v1/chat/completions",
        json={
            "model": "sotto",
            "stream": True,
            "messages": [{"role": "user", "content": _FIRST}],
        },
    ) as response:
        chat_id = response.headers["X-Sotto-Chat-Id"]
        async for line in response.aiter_lines():
            if line == "data: [DONE]":
                seen_at_done.append(_title(store, chat_id))
            elif line.startswith("data: {"):
                json.loads(line[len("data: ") :])

    assert seen_at_done == ["Lisbon Weekend Trip"]
