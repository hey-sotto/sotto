# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors

"""Tests for the chat completions endpoint contract (api.md sections 5-9)."""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable
from pathlib import Path

import httpx
import pytest

from orchestrator import main
from orchestrator.chat_titles import is_title_request
from orchestrator.eval.verdict import DEFAULT_RECOMMENDED
from orchestrator.main import app, get_model_client
from orchestrator.model.testing import EchoModelClient, ScriptedModelClient, ScriptedStep
from orchestrator.model.types import ModelRequest, ToolCall, ToolResult, ToolSpec, TurnContext
from orchestrator.model_prefs import ModelPrefs
from orchestrator.store import InMemoryChatStore


@pytest.fixture
async def client() -> AsyncIterator[httpx.AsyncClient]:
    """Yield an ASGI-backed HTTP client bound to the app.

    Returns:
        An httpx AsyncClient routed through the FastAPI app via ASGITransport.
    """
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as ac:
        yield ac


@pytest.fixture(autouse=True)
def echo_backend() -> AsyncIterator[None]:
    """Override the model client with an in-process echo client for every test."""
    app.dependency_overrides[get_model_client] = EchoModelClient
    yield
    app.dependency_overrides.pop(get_model_client, None)


@pytest.fixture(autouse=True)
def isolated_store(monkeypatch: pytest.MonkeyPatch) -> InMemoryChatStore:
    """Swap the process store for a fresh in-memory one per test.

    Project and chat resolution (api.md section 7) creates and reads chats, so
    each test gets an isolated store and a reset default-project cache to keep the
    routing assertions independent of the real on-disk store.

    Returns:
        The fresh in-memory store backing the app for this test.
    """
    fresh = InMemoryChatStore()
    monkeypatch.setattr("orchestrator.main.store", fresh)
    monkeypatch.setattr("orchestrator.main._default_project_id", None)
    return fresh


async def test_chat_completion_returns_model_reply(client: httpx.AsyncClient) -> None:
    """The endpoint returns the model's reply in OpenAI response shape."""
    payload = {
        "model": "sotto",
        "messages": [
            {"role": "system", "content": "you are helpful"},
            {"role": "user", "content": "hello world"},
        ],
    }

    response = await client.post("/v1/chat/completions", json=payload)

    assert response.status_code == 200
    body = response.json()
    assert body["object"] == "chat.completion"
    assert body["model"] == "sotto-test-model:latest"
    assert body["choices"][0]["message"]["role"] == "assistant"
    # The echo client returns the latest user message verbatim; no "echo:" prefix.
    assert body["choices"][0]["message"]["content"] == "hello world"
    assert body["choices"][0]["finish_reason"] == "stop"
    assert body["usage"]["total_tokens"] > 0


async def test_chat_completion_uses_injected_client(client: httpx.AsyncClient) -> None:
    """A scripted client drives the reply, proving the client is injected."""
    app.dependency_overrides[get_model_client] = lambda: ScriptedModelClient(
        [ScriptedStep(text="a scripted answer")]
    )

    response = await client.post(
        "/v1/chat/completions",
        json={"model": "sotto", "messages": [{"role": "user", "content": "anything"}]},
    )

    assert response.status_code == 200
    assert response.json()["choices"][0]["message"]["content"] == "a scripted answer"


async def test_chat_completion_rejects_empty_messages(client: httpx.AsyncClient) -> None:
    """An empty messages list is rejected with the 400 error envelope (api.md 9)."""
    response = await client.post(
        "/v1/chat/completions",
        json={"model": "sotto", "messages": []},
    )

    assert response.status_code == 400
    error = response.json()["error"]
    assert error["code"] == "messages_empty"
    assert error["type"] == "invalid_request_error"
    assert error["param"] == "messages"


async def test_unknown_openai_field_is_ignored(client: httpx.AsyncClient) -> None:
    """An unrecognized OpenAI field is silently ignored, not rejected (api.md 5.1)."""
    response = await client.post(
        "/v1/chat/completions",
        json={
            "model": "sotto",
            "messages": [{"role": "user", "content": "hi"}],
            "seed": 7,
        },
    )

    assert response.status_code == 200


async def test_known_optional_fields_are_accepted(client: httpx.AsyncClient) -> None:
    """The added optional request fields parse and do not change the 200 contract."""
    response = await client.post(
        "/v1/chat/completions",
        json={
            "model": "sotto",
            "messages": [{"role": "user", "content": "hi"}],
            "temperature": 0.7,
            "top_p": 0.9,
            "max_tokens": 64,
            "stop": ["\n\n"],
        },
    )

    assert response.status_code == 200


async def _chat_count(client: httpx.AsyncClient) -> int:
    """Count every chat the store holds, through the REST listing."""
    response = await client.get("/v1/chats", params={"limit": 200})
    assert response.status_code == 200
    return len(response.json()["items"])


async def test_completion_reports_the_served_tag(client: httpx.AsyncClient) -> None:
    """The response names the selected model's backend tag, not the request alias."""
    r = await client.post(
        "/v1/chat/completions",
        json={"model": "sotto", "messages": [{"role": "user", "content": "hi"}]},
    )
    assert r.status_code == 200
    assert r.json()["model"] == "sotto-test-model:latest"
    assert "system_fingerprint" not in r.json()


@pytest.mark.parametrize(
    "alias", ["sotto-auto", "sotto-fast", "sotto-quality", "sotto-local", "gemma4:26b-mlx"]
)
async def test_an_unknown_model_is_rejected_before_a_chat_exists(
    client: httpx.AsyncClient, alias: str
) -> None:
    """Any model but "sotto" is a 404 that leaves no orphan chat (api.md 6)."""
    before = await _chat_count(client)
    r = await client.post(
        "/v1/chat/completions",
        json={"model": alias, "messages": [{"role": "user", "content": "hi"}]},
    )
    assert r.status_code == 404
    error = r.json()["error"]
    assert error["code"] == "model_not_found"
    assert error["type"] == "not_found"
    assert error["param"] == "model"
    assert error["message"] == f"model '{alias}' is not served; send \"sotto\""
    assert await _chat_count(client) == before


async def test_id_conflict_returns_400(client: httpx.AsyncClient) -> None:
    """A header/body project-id disagreement returns 400 id_conflict (api.md 7.3)."""
    response = await client.post(
        "/v1/chat/completions",
        json={
            "model": "sotto",
            "messages": [{"role": "user", "content": "hi"}],
            "project_id": "proj_body",
        },
        headers={"X-Sotto-Project-Id": "proj_header"},
    )

    assert response.status_code == 400
    error = response.json()["error"]
    assert error["code"] == "id_conflict"
    assert error["type"] == "invalid_request_error"


async def test_unknown_project_returns_404(
    client: httpx.AsyncClient, isolated_store: InMemoryChatStore
) -> None:
    """An unknown project id returns 404 project_not_found (api.md 7.3)."""
    response = await client.post(
        "/v1/chat/completions",
        json={"model": "sotto", "messages": [{"role": "user", "content": "hi"}]},
        headers={"X-Sotto-Project-Id": "proj_missing"},
    )

    assert response.status_code == 404
    assert response.json()["error"]["code"] == "project_not_found"


async def test_unknown_chat_returns_404(
    client: httpx.AsyncClient, isolated_store: InMemoryChatStore
) -> None:
    """An unknown chat id under a real project returns 404 chat_not_found (api.md 7.3)."""
    project = isolated_store.create_project("home")

    response = await client.post(
        "/v1/chat/completions",
        json={"model": "sotto", "messages": [{"role": "user", "content": "hi"}]},
        headers={"X-Sotto-Project-Id": project.id, "X-Sotto-Chat-Id": "chat_missing"},
    )

    assert response.status_code == 404
    assert response.json()["error"]["code"] == "chat_not_found"


async def test_missing_chat_id_creates_chat(client: httpx.AsyncClient) -> None:
    """A request with no chat id creates one and returns its id (api.md 7.3)."""
    response = await client.post(
        "/v1/chat/completions",
        json={"model": "sotto", "messages": [{"role": "user", "content": "hi"}]},
    )

    assert response.status_code == 200
    body = response.json()
    assert body["chat_id"]
    assert response.headers["X-Sotto-Chat-Id"] == body["chat_id"]


async def test_non_streamed_response_shape_and_headers(client: httpx.AsyncClient) -> None:
    """The non-streamed 200 matches api.md 8.1 in body and echoed headers."""
    response = await client.post(
        "/v1/chat/completions",
        json={"model": "sotto", "messages": [{"role": "user", "content": "hi"}]},
    )

    assert response.status_code == 200
    body = response.json()
    assert body["object"] == "chat.completion"
    assert len(body["choices"]) == 1
    assert {"prompt_tokens", "completion_tokens", "total_tokens"} <= body["usage"].keys()
    assert body["project_id"]
    assert body["chat_id"]
    assert response.headers["X-Sotto-Project-Id"] == body["project_id"]
    assert response.headers["X-Sotto-Chat-Id"] == body["chat_id"]


async def test_body_field_routing_resolves_without_headers(
    client: httpx.AsyncClient, isolated_store: InMemoryChatStore
) -> None:
    """Body project/chat fields resolve when no header is present (api.md 7.2)."""
    project = isolated_store.create_project("home")
    chat = isolated_store.create_chat(project.id)

    response = await client.post(
        "/v1/chat/completions",
        json={
            "model": "sotto",
            "messages": [{"role": "user", "content": "hi"}],
            "project_id": project.id,
            "chat_id": chat.id,
        },
    )

    assert response.status_code == 200
    body = response.json()
    assert body["project_id"] == project.id
    assert body["chat_id"] == chat.id


async def test_non_streamed_persists_user_then_assistant(
    client: httpx.AsyncClient, isolated_store: InMemoryChatStore
) -> None:
    """The non-streamed path persists the user turn then its reply (data-and-rest.md 6)."""
    response = await client.post(
        "/v1/chat/completions",
        json={"model": "sotto", "messages": [{"role": "user", "content": "hi"}]},
    )

    assert response.status_code == 200
    chat_id = response.json()["chat_id"]
    messages = isolated_store.list_messages(chat_id).items
    # The echo backend replies with the user text, so both messages read "hi".
    assert [(m.role, m.content) for m in messages] == [("user", "hi"), ("assistant", "hi")]


async def test_blank_routing_header_falls_back_to_default(client: httpx.AsyncClient) -> None:
    """A blank routing header is treated as absent, not an unknown id (api.md 7.3)."""
    response = await client.post(
        "/v1/chat/completions",
        json={"model": "sotto", "messages": [{"role": "user", "content": "hi"}]},
        headers={"X-Sotto-Project-Id": "", "X-Sotto-Chat-Id": ""},
    )

    assert response.status_code == 200
    assert response.json()["project_id"]


def test_selected_model_falls_back_to_the_packaged_recommendation(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """With no pick and no SOTTO_MODEL, the packaged recommendation is the model."""
    monkeypatch.delenv("SOTTO_MODEL", raising=False)
    monkeypatch.setattr(main, "model_prefs", ModelPrefs(tmp_path / "p.json"))
    monkeypatch.setattr(main, "packaged_comparison", None)
    assert main.selected_model() == DEFAULT_RECOMMENDED


# --- the selected model is the dispatched backend tag (issues #26, #418) -----


def _capture_scripted(reply: str = "ok") -> ScriptedModelClient:
    """Install a single ScriptedModelClient instance as the model client.

    The same instance is returned on every dependency resolution so its
    ``calls`` list accumulates the dispatched ModelRequests for inspection.

    Arguments:
        reply: The text the scripted step emits.

    Returns:
        The installed ScriptedModelClient, whose ``calls`` capture the dispatch.
    """
    scripted = ScriptedModelClient([ScriptedStep(text=reply)])
    app.dependency_overrides[get_model_client] = lambda: scripted
    return scripted


async def test_the_selected_model_is_dispatched(
    client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A turn dispatches the selected model and reports it (api.md 6)."""
    monkeypatch.setenv("SOTTO_MODEL", "model:26b")
    scripted = _capture_scripted()

    response = await client.post(
        "/v1/chat/completions",
        json={"model": "sotto", "messages": [{"role": "user", "content": "hi"}]},
    )

    assert response.status_code == 200
    assert scripted.calls[0].model == "model:26b"
    assert response.json()["model"] == "model:26b"


async def test_the_selected_model_is_dispatched_when_streaming(
    client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The streamed path dispatches the same selected model as the buffered one."""
    monkeypatch.setenv("SOTTO_MODEL", "model:26b")
    scripted = _capture_scripted()

    response = await client.post(
        "/v1/chat/completions",
        json={
            "model": "sotto",
            "stream": True,
            "messages": [{"role": "user", "content": "hello"}],
        },
    )

    assert response.status_code == 200
    # Reading the body drives the SSE generator, which dispatches the turn.
    assert response.text
    assert scripted.calls[0].model == "model:26b"


async def test_a_new_pick_serves_the_next_turn(
    client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Picking a model in an app changes the very next turn's model."""
    prefs = ModelPrefs(tmp_path / "prefs.json")
    monkeypatch.setattr(main, "model_prefs", prefs)
    scripted = _capture_each()
    body = {"model": "sotto", "messages": [{"role": "user", "content": "hi"}]}

    first = await client.post("/v1/chat/completions", json=body)
    prefs.set_active("picked:model")
    second = await client.post("/v1/chat/completions", json=body)

    assert first.json()["model"] == "sotto-test-model:latest"
    assert second.json()["model"] == "picked:model"
    assert scripted.calls[-1].model == "picked:model"


def _system_text(scripted: ScriptedModelClient) -> str:
    """Return the leading system message text of the first dispatched request."""
    messages = scripted.calls[0].messages
    assert messages[0].role == "system"
    return messages[0].content or ""


def _capture_each(reply: str = "ok") -> ScriptedModelClient:
    """Install a matcher-driven client that answers every call, capturing each.

    Unlike ``_capture_scripted`` (one fixed step), a matcher returns the same
    step for any request, so a test can dispatch several turns through one client
    and inspect each request via ``calls``.

    Arguments:
        reply: The text every step emits.

    Returns:
        The installed ScriptedModelClient, whose ``calls`` capture every dispatch.
    """
    scripted = ScriptedModelClient(matcher=lambda _request: ScriptedStep(text=reply))
    app.dependency_overrides[get_model_client] = lambda: scripted
    return scripted


def _reply_calls(scripted: ScriptedModelClient) -> list[ModelRequest]:
    """Return the turns' reply requests, leaving out each new chat's title call (#396).

    Arguments:
        scripted: The client whose calls to filter.

    Returns:
        The reply requests, in dispatch order.
    """
    return [call for call in scripted.calls if not is_title_request(call)]


async def test_project_instructions_thread_into_the_system_prompt(
    client: httpx.AsyncClient, isolated_store: InMemoryChatStore
) -> None:
    """A project's instructions reach the assembled system prompt (agent-loop 7)."""
    project = isolated_store.create_project("work", instructions="Always answer in metric units.")
    scripted = _capture_scripted()

    response = await client.post(
        "/v1/chat/completions",
        json={"model": "sotto", "messages": [{"role": "user", "content": "hi"}]},
        headers={"X-Sotto-Project-Id": project.id},
    )

    assert response.status_code == 200
    text = _system_text(scripted)
    assert "## Project instructions" in text
    assert "Always answer in metric units." in text


async def test_per_project_instructions_select_independently(
    client: httpx.AsyncClient, isolated_store: InMemoryChatStore
) -> None:
    """Two projects each contribute their own instructions, never each other's."""
    work = isolated_store.create_project("work", instructions="Be terse.")
    home = isolated_store.create_project("home", instructions="Be warm and chatty.")
    scripted = _capture_each()

    await client.post(
        "/v1/chat/completions",
        json={"model": "sotto", "messages": [{"role": "user", "content": "hi"}]},
        headers={"X-Sotto-Project-Id": work.id},
    )
    await client.post(
        "/v1/chat/completions",
        json={"model": "sotto", "messages": [{"role": "user", "content": "hi"}]},
        headers={"X-Sotto-Project-Id": home.id},
    )

    calls = _reply_calls(scripted)
    assert "Be terse." in (calls[0].messages[0].content or "")
    assert "Be warm and chatty." not in (calls[0].messages[0].content or "")
    assert "Be warm and chatty." in (calls[1].messages[0].content or "")
    assert "Be terse." not in (calls[1].messages[0].content or "")


class _NullDispatcher:
    """A dispatcher stand-in: its presence turns tool exposure on, no call is made."""

    async def dispatch(
        self,
        call: ToolCall,
        spec: ToolSpec,
        *,
        requires_confirmation: bool,
        peer_id: str | None = None,
        on_confirm_wait: Callable[[], None] | None = None,
    ) -> ToolResult:
        return ToolResult(status="ok", output={})


@pytest.fixture
def tools_on(monkeypatch: pytest.MonkeyPatch) -> None:
    """Install a dispatcher so a turn exposes enabled tools as callable schemas."""
    monkeypatch.setattr("orchestrator.main._tool_dispatcher", _NullDispatcher())


@pytest.mark.usefixtures("tools_on")
async def test_tool_policy_rows_thread_into_enabled_tools(
    client: httpx.AsyncClient, isolated_store: InMemoryChatStore
) -> None:
    """A global policy row makes an off-by-default tool a callable function.

    A project override for a phone tool cannot widen access, so it does not make
    the tool callable: only the global row does (tools.md 4.2).
    """
    legacy = isolated_store.create_project("work", tool_overrides={"send_sms": True})
    isolated_store.set_tool_policy("set_timer", "global", None, True)
    scripted = _capture_each()

    await client.post(
        "/v1/chat/completions",
        json={"model": "sotto", "messages": [{"role": "user", "content": "hi"}]},
        headers={"X-Sotto-Project-Id": legacy.id},
    )

    calls = _reply_calls(scripted)
    names = {t.name for t in calls[0].tools}
    assert "set_timer" in names
    assert "send_sms" not in names
    assert "## Tools that exist but are OFF" in (calls[0].messages[0].content or "")


@pytest.mark.usefixtures("tools_on")
async def test_project_scoped_rows_do_not_leak_between_projects(
    client: httpx.AsyncClient, isolated_store: InMemoryChatStore
) -> None:
    """A row scoped to project A narrows only A's turns, never a turn on project B."""
    project_a = isolated_store.create_project("a")
    project_b = isolated_store.create_project("b")
    isolated_store.set_tool_policy("set_timer", "global", None, True)
    isolated_store.set_tool_policy("set_timer", "project", project_a.id, False)
    scripted = _capture_each()
    body = {"model": "sotto", "messages": [{"role": "user", "content": "hi"}]}

    await client.post(
        "/v1/chat/completions", json=body, headers={"X-Sotto-Project-Id": project_a.id}
    )
    await client.post(
        "/v1/chat/completions", json=body, headers={"X-Sotto-Project-Id": project_b.id}
    )

    calls = _reply_calls(scripted)
    assert "set_timer" not in {t.name for t in calls[0].tools}
    assert "set_timer" in {t.name for t in calls[1].tools}


@pytest.mark.usefixtures("tools_on")
async def test_streamed_completion_exposes_enabled_tools(
    client: httpx.AsyncClient, isolated_store: InMemoryChatStore
) -> None:
    """Tool exposure works on the streamed path as well as the buffered one."""
    isolated_store.set_tool_policy("set_timer", "global", None, True)
    scripted = _capture_each()

    async with client.stream(
        "POST",
        "/v1/chat/completions",
        json={
            "model": "sotto",
            "stream": True,
            "messages": [{"role": "user", "content": "hi"}],
        },
    ) as response:
        assert response.status_code == 200
        await response.aread()

    calls = _reply_calls(scripted)
    assert "set_timer" in {t.name for t in calls[0].tools}


async def test_header_project_id_wins_over_body_and_is_echoed(
    client: httpx.AsyncClient, isolated_store: InMemoryChatStore
) -> None:
    """The header is canonical; with no body field it resolves and is echoed."""
    project = isolated_store.create_project("work")

    response = await client.post(
        "/v1/chat/completions",
        json={"model": "sotto", "messages": [{"role": "user", "content": "hi"}]},
        headers={"X-Sotto-Project-Id": project.id},
    )

    assert response.status_code == 200
    assert response.json()["project_id"] == project.id
    assert response.headers["X-Sotto-Project-Id"] == project.id


async def test_streamed_path_echoes_resolved_project_id(
    client: httpx.AsyncClient, isolated_store: InMemoryChatStore
) -> None:
    """The streamed SSE response also echoes the resolved project id (api.md 7.4)."""
    project = isolated_store.create_project("work")

    async with client.stream(
        "POST",
        "/v1/chat/completions",
        json={
            "model": "sotto",
            "messages": [{"role": "user", "content": "hi"}],
            "stream": True,
        },
        headers={"X-Sotto-Project-Id": project.id},
    ) as response:
        assert response.status_code == 200
        assert response.headers["X-Sotto-Project-Id"] == project.id


# --- store=false: the truly stateless completion (api.md 7.5) ---


async def test_store_false_creates_no_chat(
    client: httpx.AsyncClient, isolated_store: InMemoryChatStore
) -> None:
    """``store: false`` with no chat id persists nothing at all (api.md 7.5)."""
    response = await client.post(
        "/v1/chat/completions",
        json={
            "model": "sotto",
            "messages": [{"role": "user", "content": "hi"}],
            "store": False,
        },
    )

    assert response.status_code == 200
    body = response.json()
    assert body["chat_id"] is None
    assert "X-Sotto-Chat-Id" not in response.headers
    # The project still resolves (it is read-only context), but no chat is born.
    assert body["project_id"]
    assert isolated_store.list_chats().items == []


async def test_store_false_with_known_chat_persists_no_messages(
    client: httpx.AsyncClient, isolated_store: InMemoryChatStore
) -> None:
    """``store: false`` against an existing chat writes no messages (api.md 7.5)."""
    project = isolated_store.create_project("home")
    chat = isolated_store.create_chat(project.id)

    response = await client.post(
        "/v1/chat/completions",
        json={
            "model": "sotto",
            "messages": [{"role": "user", "content": "hi"}],
            "project_id": project.id,
            "chat_id": chat.id,
            "store": False,
        },
    )

    assert response.status_code == 200
    body = response.json()
    # The resolved chat is still echoed: the client asked for it, it exists.
    assert body["chat_id"] == chat.id
    assert response.headers["X-Sotto-Chat-Id"] == chat.id
    assert isolated_store.list_messages(chat.id).items == []


async def test_store_false_still_rejects_an_unknown_chat(
    client: httpx.AsyncClient, isolated_store: InMemoryChatStore
) -> None:
    """A bad chat id is a client bug even when nothing will be stored (api.md 7.5)."""
    project = isolated_store.create_project("home")

    response = await client.post(
        "/v1/chat/completions",
        json={
            "model": "sotto",
            "messages": [{"role": "user", "content": "hi"}],
            "store": False,
        },
        headers={"X-Sotto-Project-Id": project.id, "X-Sotto-Chat-Id": "chat_missing"},
    )

    assert response.status_code == 404
    assert response.json()["error"]["code"] == "chat_not_found"


async def test_store_false_streamed_creates_no_chat(
    client: httpx.AsyncClient, isolated_store: InMemoryChatStore
) -> None:
    """The streamed path honors ``store: false`` too (api.md 7.5)."""
    async with client.stream(
        "POST",
        "/v1/chat/completions",
        json={
            "model": "sotto",
            "messages": [{"role": "user", "content": "hi"}],
            "stream": True,
            "store": False,
        },
    ) as response:
        assert response.status_code == 200
        assert "X-Sotto-Chat-Id" not in response.headers
        async for _ in response.aiter_lines():
            pass

    assert isolated_store.list_chats().items == []


async def test_store_defaults_to_true(
    client: httpx.AsyncClient, isolated_store: InMemoryChatStore
) -> None:
    """Omitting ``store`` keeps the stateful default (api.md 7.3, 7.5)."""
    response = await client.post(
        "/v1/chat/completions",
        json={"model": "sotto", "messages": [{"role": "user", "content": "hi"}]},
    )

    assert response.status_code == 200
    assert response.json()["chat_id"]
    assert len(isolated_store.list_chats().items) == 1


async def test_store_false_turn_carries_no_chat_id_in_context(
    client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A stateless turn hands the agent loop a null chat, not an empty string.

    ``TurnContext.chat_id`` is what every audited tool invocation is attributed to
    (tools.md section 7.1), where None means "chatless". Passing "" instead would
    record rows that neither the chatless filter nor any chat-scoped query finds.
    """
    seen: list[str | None] = []
    real = main.run_agent_turn_buffered

    async def recording(ctx: TurnContext, **kwargs: object) -> object:
        seen.append(ctx.chat_id)
        return await real(ctx, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(main, "run_agent_turn_buffered", recording)

    response = await client.post(
        "/v1/chat/completions",
        json={
            "model": "sotto",
            "messages": [{"role": "user", "content": "hi"}],
            "store": False,
        },
    )

    assert response.status_code == 200
    assert seen == [None]


async def test_store_null_is_treated_as_the_stateful_default(
    client: httpx.AsyncClient, isolated_store: InMemoryChatStore
) -> None:
    """An explicit ``store: null`` is accepted, not a 422 (api.md section 5.1).

    OpenAI types ``store`` as boolean-or-null, so a client that serializes unset
    optionals as explicit nulls must not be rejected. Null means "unset", which is
    the stateful default.
    """
    response = await client.post(
        "/v1/chat/completions",
        json={
            "model": "sotto",
            "messages": [{"role": "user", "content": "hi"}],
            "store": None,
        },
    )

    assert response.status_code == 200
    assert response.json()["chat_id"]
    assert len(isolated_store.list_chats().items) == 1


async def test_store_false_rejects_an_unknown_project(client: httpx.AsyncClient) -> None:
    """The stateless path still 404s an unknown project (api.md 7.3 rule 4)."""
    response = await client.post(
        "/v1/chat/completions",
        json={
            "model": "sotto",
            "messages": [{"role": "user", "content": "hi"}],
            "project_id": "proj_missing",
            "store": False,
        },
    )

    assert response.status_code == 404
    assert response.json()["error"]["code"] == "project_not_found"


async def test_store_false_streamed_writes_nothing_to_a_known_chat(
    client: httpx.AsyncClient, isolated_store: InMemoryChatStore
) -> None:
    """The streamed reply is not appended to a named chat under ``store: false``."""
    project = isolated_store.create_project("home")
    chat = isolated_store.create_chat(project.id)

    async with client.stream(
        "POST",
        "/v1/chat/completions",
        json={
            "model": "sotto",
            "messages": [{"role": "user", "content": "hi"}],
            "project_id": project.id,
            "chat_id": chat.id,
            "stream": True,
            "store": False,
        },
    ) as response:
        assert response.status_code == 200
        assert response.headers["X-Sotto-Chat-Id"] == chat.id
        async for _ in response.aiter_lines():
            pass

    assert isolated_store.list_messages(chat.id).items == []
