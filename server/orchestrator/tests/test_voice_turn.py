# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors

"""Tests for the fused voice turn (audio.md section 7).

``/v1/voice/turn`` co-locates STT, the LLM, and TTS on the Mac so the first
sentence is spoken while the model is still generating. A turn is two concurrent
HTTP requests correlated by a client-minted turn id: the audio downlink ``GET``
holds open and streams Ogg/Opus as sentences are synthesized, and the drive
``POST`` streams the uplink and returns the SSE control stream (transcript, text
deltas, audio marks, done).

These exercise the endpoint against the ASGI app with the STT, TTS, and model
clients overridden by in-process scripted fakes, so no live recognizer,
synthesizer, GPU, or network is needed. They assert the two-stream correlation,
the fixed SSE event order, the spoken audio, persistence, and the error paths the
contract specifies.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Iterator
from pathlib import Path

import httpx
import pytest

from notes_block import notes_block
from orchestrator import agent, main, voice
from orchestrator.audio import get_stt_client, get_tts_client
from orchestrator.config import MemoryRetrievalConfig
from orchestrator.embedding import LexicalEmbedder
from orchestrator.main import app
from orchestrator.memory import InMemoryMemoryStore, Memory, MemoryScope
from orchestrator.memory_retrieval import MemoryRetriever
from orchestrator.model.testing import ScriptedModelClient, ScriptedStep
from orchestrator.model_prefs import ModelPrefs
from orchestrator.sql_store import build_store
from orchestrator.stt.testing import ScriptedSttClient
from orchestrator.stt.types import Transcript
from orchestrator.tts.testing import ScriptedTtsClient
from orchestrator.vector_index import InMemoryVectorIndex
from voice_helpers import run_turn


@pytest.fixture
def scripted(request: pytest.FixtureRequest) -> Iterator[dict[str, object]]:
    """Override the STT, TTS, and model clients with scripted fakes.

    A test parametrizes the transcript, the assistant reply, and the synthesized
    audio chunks through ``request.param`` when it needs to; otherwise a small
    default turn is used.
    """
    params: dict[str, object] = getattr(request, "param", {}) or {}
    transcript = params.get("transcript", "set a timer for ten minutes")
    reply = params.get("reply", "Your ten minute timer is set.")
    audio_chunks = params.get("audio", [b"OpusHead", b"OpusTags", b"sentence-audio"])

    stt = ScriptedSttClient(
        [Transcript(text=transcript, duration=1.9, model="parakeet-tdt-0.6b-v2")]
    )  # type: ignore[arg-type]
    tts = ScriptedTtsClient(list(audio_chunks))  # type: ignore[arg-type]
    model = ScriptedModelClient([ScriptedStep(text=reply)])  # type: ignore[arg-type]

    app.dependency_overrides[get_stt_client] = lambda: stt
    app.dependency_overrides[get_tts_client] = lambda: tts
    app.dependency_overrides[voice.get_model_client] = lambda: model
    yield {"stt": stt, "tts": tts, "model": model}
    app.dependency_overrides.pop(get_stt_client, None)
    app.dependency_overrides.pop(get_tts_client, None)
    app.dependency_overrides.pop(voice.get_model_client, None)


@pytest.fixture
async def client() -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as ac:
        yield ac


async def test_spoken_turn_returns_spoken_audio(
    client: httpx.AsyncClient, scripted: dict[str, object]
) -> None:
    """A spoken question returns spoken audio and the fixed SSE event sequence."""
    post_resp, audio_bytes, events = await run_turn(client, "turn-happy")

    assert post_resp.status_code == 200
    assert post_resp.headers["content-type"].startswith("text/event-stream")
    assert post_resp.headers["x-sotto-contract"] == "1"

    # The downlink carried the synthesized audio, container header first.
    assert audio_bytes == b"OpusHeadOpusTagssentence-audio"

    names = [name for name, _ in events]
    # Exactly one transcript, then text deltas, then audio marks, then done, then [DONE].
    assert names[0] == "transcript"
    assert names[-1] == ""  # the [DONE] sentinel
    assert names[-2] == "done"
    assert "audio.mark" in names
    # Every audio.mark comes after the last text.delta (audio.md section 7.2).
    assert max(i for i, n in enumerate(names) if n == "text.delta") < min(
        i for i, n in enumerate(names) if n == "audio.mark"
    )

    transcript_data = events[0][1]
    assert isinstance(transcript_data, dict)
    assert transcript_data["text"] == "set a timer for ten minutes"

    done_data = events[-2][1]
    assert isinstance(done_data, dict)
    assert done_data["assistant_text"] == "Your ten minute timer is set."
    assert done_data["finish_reason"] == "stop"


async def test_turn_persists_user_and_assistant_to_store(
    client: httpx.AsyncClient, scripted: dict[str, object]
) -> None:
    """The turn writes the user transcript and the assistant reply to ChatStore."""
    _, _, events = await run_turn(client, "turn-persist")
    done_data = events[-2][1]
    assert isinstance(done_data, dict)
    chat_id = done_data["chat_id"]
    assert isinstance(chat_id, str)

    page = main.store.list_messages(chat_id, limit=50)
    roles = [(m.role, m.content) for m in page.items]
    assert ("user", "set a timer for ten minutes") in roles
    assert ("assistant", "Your ten minute timer is set.") in roles


async def test_voice_turn_stores_only_settled_activity_with_served_last(
    client: httpx.AsyncClient, scripted: dict[str, object], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The stored voice reply carries the served item and never a running one."""
    monkeypatch.setenv("SOTTO_MODEL", "test-model:1b")
    _, _, events = await run_turn(client, "turn-activity")
    done_data = events[-2][1]
    assert isinstance(done_data, dict)

    page = main.store.list_messages(str(done_data["chat_id"]), limit=50)
    (reply,) = [m for m in page.items if m.role == "assistant"]
    assert reply.activity is not None
    assert [i["id"] for i in reply.activity][-1] == "served"
    assert all(i["state"] != "running" for i in reply.activity)
    assert reply.activity[-1]["label"] == "Answered by test-model:1b on your Mac"


@pytest.mark.parametrize(
    "scripted",
    [{"reply": "Your timer is set. It will ring in ten minutes."}],
    indirect=True,
)
async def test_multiple_sentences_emit_ordered_marks(
    client: httpx.AsyncClient, scripted: dict[str, object]
) -> None:
    """A multi-sentence reply is synthesized per sentence with ordered marks."""
    _, _, events = await run_turn(client, "turn-multi")
    marks = [data for name, data in events if name == "audio.mark"]
    assert len(marks) == 2
    assert [m["sentence_index"] for m in marks] == [0, 1]  # type: ignore[index]
    # Offsets are non-decreasing and the first sentence starts at zero.
    assert marks[0]["audio_ms_offset"] == 0  # type: ignore[index]
    assert marks[1]["audio_ms_offset"] >= marks[0]["audio_ms_offset"]  # type: ignore[index]
    # The TTS backend was asked to speak each sentence separately.
    tts = scripted["tts"]
    assert isinstance(tts, ScriptedTtsClient)
    spoken = [c.input for c in tts.calls]
    assert spoken == ["Your timer is set.", "It will ring in ten minutes."]


async def test_post_without_audio_get_times_out_with_409(
    client: httpx.AsyncClient, scripted: dict[str, object]
) -> None:
    """A drive POST whose audio GET never arrives is aborted with 409.

    The 2 s correlation window (audio.md section 7) is patched down so the test is
    fast, then a POST is sent with no matching GET.
    """
    import orchestrator.voice as voice_mod

    original = voice_mod.TURN_CORRELATION_TIMEOUT_S
    voice_mod.TURN_CORRELATION_TIMEOUT_S = 0.2
    try:
        resp = await client.post(
            "/v1/voice/turn?turn_id=orphan",
            content=b"ogg-opus",
            headers={"X-Sotto-Contract": "1", "Content-Type": "audio/ogg; codecs=opus"},
        )
    finally:
        voice_mod.TURN_CORRELATION_TIMEOUT_S = original

    assert resp.status_code == 409
    body = resp.json()
    assert body["error"]["code"] == "turn_correlation_timeout"


async def test_contract_version_mismatch_is_426(
    client: httpx.AsyncClient, scripted: dict[str, object]
) -> None:
    resp = await client.post(
        "/v1/voice/turn?turn_id=x",
        content=b"ogg",
        headers={"X-Sotto-Contract": "2", "Content-Type": "audio/ogg; codecs=opus"},
    )
    assert resp.status_code == 426


async def test_unsupported_uplink_type_is_415(
    client: httpx.AsyncClient, scripted: dict[str, object]
) -> None:
    resp = await client.post(
        "/v1/voice/turn?turn_id=x",
        json={"not": "audio"},
        headers={"X-Sotto-Contract": "1"},
    )
    assert resp.status_code == 415


async def test_missing_turn_id_is_400(
    client: httpx.AsyncClient, scripted: dict[str, object]
) -> None:
    resp = await client.post(
        "/v1/voice/turn",
        content=b"ogg",
        headers={"X-Sotto-Contract": "1", "Content-Type": "audio/ogg; codecs=opus"},
    )
    assert resp.status_code == 400


async def test_stt_failure_emits_error_event(client: httpx.AsyncClient) -> None:
    """When STT fails, the SSE stream carries an error event, not a done."""
    stt = ScriptedSttClient(unavailable=True)
    tts = ScriptedTtsClient()
    model = ScriptedModelClient([ScriptedStep(text="unused")])
    app.dependency_overrides[get_stt_client] = lambda: stt
    app.dependency_overrides[get_tts_client] = lambda: tts
    app.dependency_overrides[voice.get_model_client] = lambda: model
    try:
        _, _, events = await run_turn(client, "turn-stt-fail")
    finally:
        app.dependency_overrides.pop(get_stt_client, None)
        app.dependency_overrides.pop(get_tts_client, None)
        app.dependency_overrides.pop(voice.get_model_client, None)

    names = [name for name, _ in events]
    assert "error" in names
    assert "done" not in names
    error_data = next(data for name, data in events if name == "error")
    assert isinstance(error_data, dict)
    assert error_data["code"] == "stt_failed"


async def test_audio_get_without_a_drive_closes_within_the_window(
    client: httpx.AsyncClient,
) -> None:
    """An audio GET whose drive POST never arrives closes with EOF, not a hang.

    The GET side has its own correlation ceiling: without it, a downlink opened for
    a turn_id no POST ever drives would block on the channel queue forever and leak
    the streaming response plus its registry entry. The window is patched down so the
    test is fast.
    """
    import orchestrator.voice as voice_mod

    original = voice_mod.TURN_CORRELATION_TIMEOUT_S
    voice_mod.TURN_CORRELATION_TIMEOUT_S = 0.2
    try:
        resp = await client.get(
            "/v1/voice/turn/lonely-get/audio",
            headers={"X-Sotto-Contract": "1", "Accept": "audio/ogg"},
        )
    finally:
        voice_mod.TURN_CORRELATION_TIMEOUT_S = original

    assert resp.status_code == 200
    # No drive fed the channel, so the body is empty and the turn was dropped.
    assert resp.content == b""
    assert "lonely-get" not in voice_mod._registry._turns


async def test_routing_404_tears_down_the_correlated_downlink(
    client: httpx.AsyncClient, scripted: dict[str, object]
) -> None:
    """An unknown project_id 404s the drive and releases the correlated audio GET.

    The 404 is raised after the downlink has attached, so it must tear the turn
    down like the 409/422 paths: the audio GET receives EOF (an empty body) rather
    than hanging on the channel queue, and the registry entry does not leak.
    """
    import orchestrator.voice as voice_mod

    turn_id = "turn-bad-project"

    async def get_audio() -> httpx.Response:
        return await client.get(
            f"/v1/voice/turn/{turn_id}/audio",
            headers={"X-Sotto-Contract": "1", "Accept": "audio/ogg"},
        )

    async def drive() -> httpx.Response:
        return await client.post(
            f"/v1/voice/turn?turn_id={turn_id}&project_id=does-not-exist",
            content=b"ogg-opus-uplink",
            headers={"X-Sotto-Contract": "1", "Content-Type": "audio/ogg; codecs=opus"},
        )

    audio_task = asyncio.create_task(get_audio())
    post_resp = await drive()
    audio_resp = await audio_task

    assert post_resp.status_code == 404
    assert post_resp.json()["error"]["code"] == "project_not_found"
    # The downlink completed (did not hang) with no audio, and the turn was dropped.
    assert audio_resp.status_code == 200
    assert audio_resp.content == b""
    assert turn_id not in voice_mod._registry._turns


@pytest.mark.parametrize(
    "scripted",
    [{"transcript": "when is the product launch", "reply": "Friday."}],
    indirect=True,
)
async def test_voice_turn_recalls_global_memory_into_the_prompt(
    client: httpx.AsyncClient,
    scripted: dict[str, object],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A voice turn recalls scope-matched memories into the prompt, like a text turn.

    Symmetric with the text path (``main._recall_memories``): a fact in the shared
    memory index is recalled by an overlapping spoken query and injected before the
    model runs, so a voice turn and a same-project text turn get identical memory.
    The hit rides the transcript's turn note, never the system message.

    Arguments:
        client: The ASGI-backed HTTP client.
        scripted: The scripted STT, TTS, and model fakes for this turn.
        monkeypatch: Swaps in a recall-enabled memory stack for the process.
    """
    embedder = LexicalEmbedder()
    index = InMemoryVectorIndex()
    memory_store = InMemoryMemoryStore(embedder=embedder, index=index)
    memory_store.add_memory(
        Memory(content="The product launch is on Friday.", scope=MemoryScope.GLOBAL)
    )
    config = MemoryRetrievalConfig(
        enabled=True, top_k=6, min_similarity=0.0, token_budget=1_000_000
    )
    retriever = MemoryRetriever(embedder=embedder, index=index, store=memory_store, config=config)
    monkeypatch.setattr("orchestrator.main.memory_store", memory_store)
    monkeypatch.setattr("orchestrator.main._memory_retriever", retriever)
    monkeypatch.setattr("orchestrator.main.store", build_store("memory"))
    monkeypatch.setattr("orchestrator.main._default_project_id", None)

    _post, _audio, events = await run_turn(client, "recall-turn")

    assert any(name == "transcript" for name, _ in events)
    model = scripted["model"]
    assert model.calls, "the model was never dispatched"
    system, *_, latest = model.calls[0].messages
    assert system.role == "system"
    assert "Friday" not in (system.content or "")
    assert (latest.content or "").endswith("Related memories:\n- The product launch is on Friday.]")


async def test_voice_turn_carries_the_project_notes_block(
    client: httpx.AsyncClient,
    scripted: dict[str, object],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A voice turn in a project gets the notes block a text turn does, frozen on its
    chat for the session (agent-loop.md 7).

    Arguments:
        client: The ASGI-backed HTTP client.
        scripted: The scripted STT, TTS, and model fakes for this turn.
        monkeypatch: Swaps in a fresh store for the process.
    """
    fresh = build_store("memory")
    monkeypatch.setattr("orchestrator.main.store", fresh)
    monkeypatch.setattr("orchestrator.main._default_project_id", None)
    project = fresh.create_project("Garden", instructions="Plan the beds.")
    fresh.add_note(project.id, None, "The tomatoes go in the north bed.")
    chat = fresh.create_chat(project.id, "Beds")

    _post, _audio, events = await run_turn(
        client, "voice-notes", query=f"&project_id={project.id}&chat_id={chat.id}"
    )

    assert events[-2][0] == "done"
    model = scripted["model"]
    assert (model.calls[0].messages[0].content or "").endswith(
        "## Project instructions\nPlan the beds.\n\n"
        + notes_block("The tomatoes go in the north bed.")
    )
    after = fresh.get_chat(chat.id)
    assert after is not None
    assert after.notes_block == notes_block("The tomatoes go in the north bed.")


async def test_voice_turn_without_recall_still_answers(
    client: httpx.AsyncClient,
    scripted: dict[str, object],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """With recall off (no process retriever), a voice turn still completes.

    Arguments:
        client: The ASGI-backed HTTP client.
        scripted: The scripted STT, TTS, and model fakes for this turn.
        monkeypatch: Disables recall by clearing the process retriever.
    """
    monkeypatch.setattr("orchestrator.main._memory_retriever", None)

    post, _audio, events = await run_turn(client, "no-recall-turn")

    assert post.status_code == 200
    assert ("", "[DONE]") in events


async def test_voice_turn_dispatches_the_selected_model_with_its_notes(
    client: httpx.AsyncClient,
    scripted: dict[str, object],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """A voice turn runs on the selected model and carries that model's prompt notes.

    Arguments:
        client: The ASGI-backed HTTP client.
        scripted: The scripted STT, TTS, and model fakes for this turn.
        monkeypatch: Sets SOTTO_MODEL and the notes lookup for the turn.
        tmp_path: Holds an empty model-preferences file, so SOTTO_MODEL decides.
    """
    monkeypatch.setattr(main, "model_prefs", ModelPrefs(tmp_path / "prefs.json"))
    monkeypatch.setenv("SOTTO_MODEL", "voice:tag")
    monkeypatch.setattr(
        agent._DEFAULT_ASSEMBLER,
        "_notes_for",
        lambda tag: "Answer in one breath." if tag == "voice:tag" else None,
    )

    _post, _audio, events = await run_turn(client, "notes-turn")

    assert events[-2][0] == "done"
    model = scripted["model"]
    assert model.calls, "the model was never dispatched"
    assert model.calls[0].model == "voice:tag"
    system = model.calls[0].messages[0]
    assert system.role == "system"
    assert "Answer in one breath." in (system.content or "")


async def test_voice_turn_records_the_turn_on_a_new_app_chat(
    client: httpx.AsyncClient,
    scripted: dict[str, object],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A fused voice turn starts a listed app chat and counts its turn (api.md 7.8)."""
    fresh = build_store("memory")
    monkeypatch.setattr("orchestrator.main.store", fresh)
    monkeypatch.setattr("orchestrator.main._default_project_id", None)

    _post, _audio, events = await run_turn(client, "voice-new-chat")

    done = events[-2][1]
    assert isinstance(done, dict)
    chat = fresh.get_chat(done["chat_id"])
    assert chat is not None
    assert (chat.origin, chat.hidden, chat.user_turns) == ("app", False, 1)


async def test_voice_turn_marks_its_chat_as_the_one_to_rewarm(
    client: httpx.AsyncClient,
    scripted: dict[str, object],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A stored fused voice turn makes its chat the one the re-anchor warms again."""
    fresh = build_store("memory")
    monkeypatch.setattr("orchestrator.main.store", fresh)
    monkeypatch.setattr("orchestrator.main._default_project_id", None)
    monkeypatch.setattr("orchestrator.main._recent_chat", None)

    _post, _audio, events = await run_turn(client, "voice-recent-chat")

    done = events[-2][1]
    assert isinstance(done, dict)
    recent = main._recent_chat
    assert recent is not None and recent[0] == done["chat_id"]


async def test_voice_turn_promotes_a_hidden_chat(
    client: httpx.AsyncClient,
    scripted: dict[str, object],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The fused path is the app, never the wake overlay, so its turn promotes a wake chat."""
    fresh = build_store("memory")
    monkeypatch.setattr("orchestrator.main.store", fresh)
    monkeypatch.setattr("orchestrator.main._default_project_id", None)
    project = main.default_project()
    wake = fresh.create_chat(project.id, origin="wake", hidden=True)
    # Keep the time before the turn to compare against after it.
    started = wake.last_activity_at

    post, _audio, _events = await run_turn(
        client, "voice-promote", query=f"&project_id={project.id}&chat_id={wake.id}"
    )

    assert post.status_code == 200
    chat = fresh.get_chat(wake.id)
    assert chat is not None
    assert (chat.hidden, chat.user_turns) == (False, 1)
    assert chat.last_activity_at > started


async def test_voice_turn_project_deleted_while_creating_chat_404s(
    client: httpx.AsyncClient,
    scripted: dict[str, object],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A project deleted between its lookup and the chat's creation is a 404, not a 500."""
    import orchestrator.voice as voice_mod

    fresh = build_store("memory")
    monkeypatch.setattr("orchestrator.main.store", fresh)
    monkeypatch.setattr("orchestrator.main._default_project_id", None)
    project = fresh.create_project("Kitchen")
    create_chat = fresh.create_chat

    def delete_then_create(*args: object, **kwargs: object) -> object:
        fresh.delete_project(project.id)
        return create_chat(*args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(fresh, "create_chat", delete_then_create)
    turn_id = "voice-project-gone"

    async def get_audio() -> httpx.Response:
        return await client.get(
            f"/v1/voice/turn/{turn_id}/audio",
            headers={"X-Sotto-Contract": "1", "Accept": "audio/ogg"},
        )

    audio_task = asyncio.create_task(get_audio())
    post = await client.post(
        f"/v1/voice/turn?turn_id={turn_id}&project_id={project.id}",
        content=b"ogg-opus-uplink",
        headers={"X-Sotto-Contract": "1", "Content-Type": "audio/ogg; codecs=opus"},
    )
    audio = await audio_task

    assert post.status_code == 404
    assert post.json()["error"]["code"] == "project_not_found"
    assert audio.content == b""
    assert turn_id not in voice_mod._registry._turns
    assert fresh.list_chats().items == []


@pytest.mark.parametrize("scripted", [{"transcript": ""}], indirect=True)
async def test_voice_turn_with_empty_transcript_counts_nothing(
    client: httpx.AsyncClient,
    scripted: dict[str, object],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An empty transcript is no user turn, so it neither counts nor promotes a chat.

    The completion path skips a user message with no content the same way.
    """
    fresh = build_store("memory")
    monkeypatch.setattr("orchestrator.main.store", fresh)
    monkeypatch.setattr("orchestrator.main._default_project_id", None)
    project = main.default_project()
    wake = fresh.create_chat(project.id, origin="wake", hidden=True)
    started = wake.last_activity_at

    post, _audio, _events = await run_turn(
        client, "voice-empty", query=f"&project_id={project.id}&chat_id={wake.id}"
    )

    assert post.status_code == 200
    chat = fresh.get_chat(wake.id)
    assert chat is not None
    assert (chat.hidden, chat.user_turns) == (True, 0)
    assert chat.last_activity_at == started


async def test_voice_turn_follows_a_moved_chat(
    client: httpx.AsyncClient,
    scripted: dict[str, object],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A voice turn naming a moved chat under its old project runs in the new one (7.3)."""
    fresh = build_store("memory")
    monkeypatch.setattr("orchestrator.main.store", fresh)
    monkeypatch.setattr("orchestrator.main._default_project_id", None)
    old = fresh.create_project("Old")
    new = fresh.create_project("New")
    chat = fresh.create_chat(old.id)
    fresh.update_chat(chat.id, project_id=new.id)

    post, _audio, events = await run_turn(
        client, "voice-moved", query=f"&project_id={old.id}&chat_id={chat.id}"
    )

    assert post.status_code == 200
    assert post.headers["x-sotto-project-id"] == new.id
    assert post.headers["x-sotto-chat-id"] == chat.id
    done = events[-2][1]
    assert isinstance(done, dict)
    assert done["chat_id"] == chat.id
    assert fresh.list_messages(chat.id).items != []


async def test_voice_turn_unknown_chat_is_still_404(
    client: httpx.AsyncClient,
    scripted: dict[str, object],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An unknown chat id on the voice path stays a 404 chat_not_found."""
    fresh = build_store("memory")
    monkeypatch.setattr("orchestrator.main.store", fresh)
    monkeypatch.setattr("orchestrator.main._default_project_id", None)
    project = fresh.create_project("Home")
    turn_id = "voice-unknown-chat"

    async def get_audio() -> httpx.Response:
        return await client.get(
            f"/v1/voice/turn/{turn_id}/audio",
            headers={"X-Sotto-Contract": "1", "Accept": "audio/ogg"},
        )

    audio_task = asyncio.create_task(get_audio())
    post = await client.post(
        f"/v1/voice/turn?turn_id={turn_id}&project_id={project.id}&chat_id=chat_missing",
        content=b"ogg-opus-uplink",
        headers={"X-Sotto-Contract": "1", "Content-Type": "audio/ogg; codecs=opus"},
    )
    await audio_task

    assert post.status_code == 404
    assert post.json()["error"]["code"] == "chat_not_found"
