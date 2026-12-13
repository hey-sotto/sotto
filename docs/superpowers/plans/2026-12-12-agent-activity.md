# Agent Activity List Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Stream, store and show a per-turn list of what the agent did (tool calls, context, thinking, where it was answered), with a per-message "Think harder" toggle on typed turns.

**Architecture:** The agent loop yields a new `ActivityUpdate` agent event; `sse.py` frames it as an out-of-band `sotto.activity` `data:` event, and an `ActivityCollector` keeps the settled items for storage, the messages REST field and the non-streamed `sotto_activity` field. The phone parses the event into a `StreamEvent.Activity`, folds it into the in-flight `ChatMessage`, and renders one collapsed header above the reply. Thinking rides a new `ModelRequest.think` flag and a `ThinkingDelta` model event fed by Ollama's `message.thinking`.

**Tech Stack:** Python 3.13, FastAPI, SQLAlchemy + Alembic, pytest, the `openai` SDK (new dev dependency, test only); Kotlin, Jetpack Compose, kotlinx.serialization, JUnit.

**Spec:** `docs/superpowers/specs/2026-12-12-agent-activity-design.md` (source of truth; its decisions are closed).

## Global Constraints

- Guides first: every worker reads `CLAUDE.md`, `server/orchestrator/CLAUDE.md` (Python tasks), `app/CLAUDE.md` (phone tasks), and `app/app/src/main/java/com/doyledit/sotto/voice/CLAUDE.md` for anything near the composer. `app/.../sotto/outbox/CLAUDE.md` for phone-answered turns.
- Wire: `{"object": "sotto.activity", "item": {id, kind, state, label, tool, started_at, ended_at, summary, detail}}`. `kind` in `tool|context|thinking|served`; `state` in `running|done|failed|skipped`. Label at most 80 chars, summary at most 80, detail at most 4000, plain text. Items that start `running` are sent twice with the same id; items settled when first known are sent once; client replaces by id and keeps first-seen order.
- Ids: `ctx_notes`, `ctx_memory`, `think_<round>`, `tool_<round>_<index>` (index as `turn_tool_calls` keys calls), `served`.
- Header `X-Sotto-Think`: accepted values `1`, `true`, `yes` (case-insensitive, trimmed); blank is absent; anything else is `400` code `invalid_think`, before any side effect. Ignored when `X-Sotto-Voice` is also set. `think: true` is sent on every model round of that turn only; otherwise `think: false`.
- Non-streamed field `sotto_activity` (top-level array); REST field `activity` on assistant messages. Both additive, no version change. Settled items sealed like content (`EncryptedJSON`).
- No phone number or phone-resolved value in any label, summary or detail. `send_sms` and `place_call` name the recipient only when the argument has no digit run of 3 or more, else "a contact". Phone-tool display functions read only `ToolResult.status` and the Mac's own call arguments.
- The served label uses the served model tag. No real model name appears in code or tests (use `test-model:1b`).
- First-token latency must not regress: context items go out before the first model call, and activity emission never awaits the client.
- Python: `uv` only, Google docstrings with "Arguments:", modern typing, AGPL headers (`python3 scripts/license_headers.py --apply`, also for Kotlin). Kotlin: MVI, `ChatCompletionsClient` decorators forward every argument, TalkBack wording in `ui/a11y/SpokenText.kt`, diagnostics log schema stays closed (never log a label or detail).
- Prose and UI copy: no em dashes, product name lowercase "sotto", icons from the icon library, no emoji. Commit messages are Conventional Commits with no attribution lines.
- New dependency: `openai` as a dev dependency (`uv add --dev openai`). The coordinator should confirm this before Task 3 runs.

## Gates

- Python gate (end of every Python task): `cd server/orchestrator && uv run ruff format --check . && uv run ruff check . && uv run pytest` (focused loop: `uv run pytest <file> -x`; the full run once per task).
- Android gate (end of every phone task): `cd app && ./gradlew ktlintCheck detekt test`.

## Review Focus

1. A turn that errors or is cancelled while an item is `running` must not store or replay a `running` item. Pinned in Task 10.
2. A newer Mac sending an unknown `kind` or `state`, or an activity event with missing fields, must not drop the reply or crash the phone. Pinned in Task 12.
3. A model-written query longer than 80 chars must give a clamped label, and a 5000-char reasoning must give a 4000-char detail. Pinned in Tasks 4 and 7.
4. `think: true` with a model that returns no reasoning must add no empty `thinking` item. Pinned in Task 7.
5. A turn with many calls (8 rounds, several calls each) must keep the collapsed header to one line and the reply text position stable. Pinned in Task 17.

---

### Task 1: Verify native thinking against the pinned Ollama

**Files:**
- Create: `server/orchestrator/tests/test_gpu_thinking.py`, `server/orchestrator/tests/fixtures/ollama_think_stream.ndjson`
- Test: same

**Interfaces:**
- Produces: the recorded fixture used by Task 2 (`ollama_think_stream.ndjson`: NDJSON lines of a real `/api/chat` stream with `think: true`, tools omitted).

- [ ] **Step 1: Write the gpu test** (`pytestmark = pytest.mark.gpu`, mirror `tests/test_gpu_serving.py` for `_model_tag()` and `OLLAMA_HOST`). First assert the engine: `GET /api/version` equals `pinned_engine` from `eval/comparison/v1/comparison.json` (0.40.21).

```python
def test_think_true_streams_reasoning_in_message_thinking() -> None:
    lines = _stream_chat(think=True, prompt="What is 17 * 24? Answer with the number.")
    thinking = "".join(l["message"].get("thinking", "") for l in lines if "message" in l)
    content = "".join(l["message"].get("content", "") for l in lines if "message" in l)
    assert thinking.strip() != ""
    assert "408" in content
    assert "<think>" not in content and "</think>" not in content
    assert lines[-1]["done"] is True

def test_think_false_streams_no_thinking_field() -> None:
    lines = _stream_chat(think=False, prompt="Say hi.")
    assert all(not l["message"].get("thinking") for l in lines if "message" in l)
```

- [ ] **Step 2: Run on the mini (or any host with the pinned engine):** `cd server/orchestrator && uv run pytest -m gpu tests/test_gpu_thinking.py -v`. Expected: PASS. If `message.thinking` is absent on 0.40.21, STOP and report to the coordinator; the design depends on it.
- [ ] **Step 3: Record the fixture.** `_stream_chat` writes the raw lines to the path in `SOTTO_RECORD_THINK_FIXTURE` when set. Record once with a short prompt so the file stays under 20 KB, then commit it. Strip nothing but the `created_at` noise if desired; keep field names exact.
- [ ] **Step 4: Add the non-gpu guard** `test_think_fixture_has_separate_thinking_and_content_lines` in the same file but outside the gpu marker (put the gpu tests in a class marked `@pytest.mark.gpu`, or split to `tests/test_think_fixture.py`): assert at least one line has `message.thinking` non-empty with empty `content`, at least one line has non-empty `content` with no `thinking`, last line `done` true.
- [ ] **Step 5: Run `uv run pytest tests/test_think_fixture.py -v` (PASS), Python gate, commit** `test(orchestrator): verify and record native Ollama thinking stream`.

### Task 2: `ThinkingDelta` and per-request thinking in the model layer

**Files:**
- Modify: `server/orchestrator/src/orchestrator/model/types.py` (L123 event union, L127 `ModelRequest`), `model/backends/ollama.py` (`_build_body` L127, `stream` L291-373), `model/testing.py` (`ScriptedStep`), `docs/specs/agent-loop.md` (3.3 ordering, 3.4 `ModelRequest`, section 4 thinking rule)
- Test: `server/orchestrator/tests/test_ollama_client.py`, `tests/test_scripted_client.py`

**Interfaces:**
- Produces: `ThinkingDelta(text: str)` dataclass; `type ModelEvent = ThinkingDelta | TextDelta | ToolCallEmitted | Completed`; `ModelRequest.think: bool = False`; `ScriptedStep.thinking: str = ""` (emitted as one `ThinkingDelta` before text and tool calls, chunked by `chunk_size`).

- [ ] **Step 1: Failing tests** in `test_ollama_client.py`:
  - `test_think_true_request_body_sends_think_true`: `ModelRequest(..., think=True)` body has `captured["think"] is True`.
  - `test_default_request_body_still_sends_think_false` (existing `test_request_body_uses_native_chat_shape` stays, `captured["think"] is False`).
  - `test_stream_yields_thinking_deltas_before_text_from_recorded_fixture`: feed `tests/fixtures/ollama_think_stream.ndjson` through `_client_with_ndjson`; assert events are zero or more `ThinkingDelta`, then `TextDelta`s, then one `Completed`; `"".join(thinking)` equals the fixture's thinking text; no `TextDelta.text` contains `<think>`.
  - `test_thinking_text_never_enters_text_deltas`.
  In `test_scripted_client.py`: `test_scripted_step_thinking_emits_thinking_delta_first`.
- [ ] **Step 2: Run, expect FAIL** (`ThinkingDelta` not defined).
- [ ] **Step 3: Implement** `ThinkingDelta`, `ModelRequest.think`, `_build_body` uses `"think": request.think`, `stream` yields `ThinkingDelta(message["thinking"])` when non-empty (before the same line's content), `ScriptedStep.thinking`. Other `TextDelta` consumers use `isinstance` and ignore the new type (`chat_titles.py:249`, `memory_capture.py:413`, `note_extraction.py:709`, `eval/surfaces.py:267`, `eval/judge.py:262`); confirm none uses `match` with an exhaustive default that raises.
- [ ] **Step 4: Contract.** `agent-loop.md`: 3.3 ordering becomes "zero or more `ThinkingDelta`, then zero or more `TextDelta`, then zero or more `ToolCallEmitted`, then one `Completed`"; 3.4 lists `think`; section 4 sentence "disabled unconditionally, not user-selectable" is rewritten (replace, not append) to "off unless `X-Sotto-Think` asks for it on a typed turn, per request". Also edit `server/orchestrator/CLAUDE.md` L39-42 in Task 18, not here.
- [ ] **Step 5: Run focused tests (PASS), Python gate, commit** `feat(orchestrator): per-request thinking in the model layer`.

### Task 3: Activity model, wire framing and stock-client safety

**Files:**
- Create: `server/orchestrator/src/orchestrator/activity.py`, `server/orchestrator/tests/test_activity.py`, `server/orchestrator/tests/test_activity_stock_client.py`
- Modify: `model/types.py` (`ActivityItem`, `ActivityUpdate`, `AgentEvent`), `sse.py` (`sse_chat_stream`), `docs/specs/api.md` (8.2 shape, 8.3 order rule, 8.4, 12 checklist), `docs/specs/testing.md` (section 6 framing rules), `pyproject.toml` (dev dep `openai`)
- Test: files above, plus `tests/test_streaming.py`

**Interfaces:**
- Produces in `model/types.py`: `type ActivityKind = Literal["tool","context","thinking","served"]`, `type ActivityState = Literal["running","done","failed","skipped"]`, `@dataclass(frozen=True, slots=True) class ActivityItem(id: str, kind: ActivityKind, state: ActivityState, label: str, tool: str | None = None, started_at: float | None = None, ended_at: float | None = None, summary: str | None = None, detail: str | None = None)`, `@dataclass(slots=True) class ActivityUpdate(item: ActivityItem)`, `AgentEvent` gains `ActivityUpdate`.
- Produces in `activity.py`: constants `LABEL_MAX = 80`, `SUMMARY_MAX = 80`, `DETAIL_MAX = 4000`; `clamp(text: str | None, limit: int) -> str | None` (cuts to `limit` including a trailing `...`); `make_item(**fields) -> ActivityItem` (clamps label, summary, detail); `item_to_wire(item) -> dict[str, object]`; `activity_event(item) -> dict[str, object]` (`{"object": "sotto.activity", "item": ...}`); `tool_item_id(round: int, index: int) -> str`, `think_item_id(round: int) -> str`, `CTX_NOTES_ID`, `CTX_MEMORY_ID`, `SERVED_ID`; `served_item(model: str, *, now: float) -> ActivityItem` (id `served`, label `f"Answered by {model} on your Mac"`); `LOCAL_SERVED_LABEL = "Answered on the phone"`; `class ActivityCollector` with `add(item) -> None` (replace by id, keep first-seen order), `settled(*, now: float) -> list[ActivityItem]` (a still-`running` item becomes `failed`, summary "Interrupted", `ended_at=now`).
- `sse_chat_stream(..., collector: ActivityCollector | None = None)`: each `ActivityUpdate` is passed to `collector.add` and framed with `_event(activity_event(item))` in arrival order between the role-first and terminal chunks.

- [ ] **Step 1: Failing tests** (`test_activity.py`): `test_clamp_cuts_label_to_80_chars`, `test_make_item_clamps_summary_80_and_detail_4000`, `test_item_to_wire_has_exactly_the_nine_keys`, `test_activity_event_object_is_sotto_activity`, `test_tool_item_id_format` (`tool_item_id(2, 5) == "tool_2_5"`), `test_think_item_id` (`"think_1"`), `test_collector_replaces_by_id_and_keeps_first_seen_order`, `test_collector_settled_marks_running_failed_interrupted`, `test_served_item_label_uses_given_model_tag`. In `test_streaming.py`: `test_activity_events_sit_between_role_chunk_and_terminal_chunk` (event with `object == "sotto.activity"`, role chunk first, `finish_reason == "stop"` chunk is the last chunk-shaped JSON, `[DONE]` last), `test_activity_event_does_not_delay_a_following_content_chunk` (content chunk is yielded after one `await` with no timer).
- [ ] **Step 2: Stock-client test** (`test_activity_stock_client.py`): `test_openai_sdk_streams_reply_intact_with_activity_events`: serve the app with a `ScriptedModelClient` that triggers a server tool call (activity running and done, a context item), read it with `openai.OpenAI(base_url=..., http_client=httpx client over ASGI/ `httpx.MockTransport` of the streamed bytes)` and `client.chat.completions.create(stream=True)`; assert no exception, `"".join(delta.content or "")` equals the scripted reply, and exactly one chunk has `finish_reason == "stop"`. Add a second `test_openai_sdk_nonstreamed_ignores_sotto_activity` after Task 11 lands (leave it as a Task 11 step).
- [ ] **Step 3: Run, expect FAIL.** Then implement as per Interfaces (`uv add --dev openai`; commit `pyproject.toml` and `uv.lock`).
- [ ] **Step 4: Contracts.** `api.md` 8.2 documents the event shape and field limits; 8.3 order rule is rewritten from "exactly this order" to the five-step order plus "zero or more `sotto.activity` events between the role-first chunk and the terminal chunk, interleaved with content chunks"; 8.4 names the event as one clients ignore; 12 gains "activity events never break a stock client". `testing.md` 6 framing rules count only chunk-shaped JSON (`object == "chat.completion.chunk"`) for the one-role and one-stop rules.
- [ ] **Step 5: Run focused tests (PASS), Python gate, license headers, commit** `feat(orchestrator): sotto.activity event model and framing`.

### Task 4: Per-tool display functions

**Files:**
- Modify: `server/orchestrator/src/orchestrator/tools.py`, `docs/specs/tools.md` (new subsection after 1.1: display functions)
- Test: `server/orchestrator/tests/test_tool_display.py`

**Interfaces:**
- Consumes: `ToolCall`, `ToolResult` (`model/types.py`), `search.SearchResult` shape in `web_search` output (`{"results": [{title, url, snippet}]}`), `activity.clamp`.
- Produces: `@dataclass(frozen=True, slots=True) class ToolLabels(label: str, summary: str | None = None, detail: str | None = None)`; `type DisplayFn = Callable[[ToolCall, ToolResult | None], ToolLabels]` (result `None` while running: present-tense label, no summary); `TOOL_DISPLAY: dict[str, DisplayFn]`; `display_for(call: ToolCall, result: ToolResult | None) -> ToolLabels` (generic fallback `Used \`tool_name\`` / past or present variants; always clamped to 80/80/4000); `item_state_for(result: ToolResult) -> ActivityState` (`ok` -> done; `denied` with `decision == "denied"` -> skipped; every other status -> failed); `recipient_phrase(arg: object) -> str` (the argument when it has no run of 3 or more digits, else `"a contact"`).
- Phone-tool display functions (`send_sms`, `place_call`, `set_timer`, `set_alarm`, `open_app`, ...) read `result.status` and `call.arguments` only. `web_search` may read `result.output` (a Mac tool): label `Searching the web for <query>` then `Searched the web for <query>`, summary `"5 results"`, detail titles and URLs one per line.

- [ ] **Step 1: Failing tests** (`test_tool_display.py`):
  - `test_web_search_running_label_is_present_tense` and `test_web_search_done_has_summary_and_titles_urls_detail`.
  - `test_long_query_label_is_clamped_to_80` (`len(label) <= 80`).
  - `test_send_sms_names_a_contact_with_no_digits` (`to="Mum"` gives a label containing `Mum`).
  - `test_send_sms_and_place_call_say_a_contact_when_argument_has_three_digits` (`to="Mum 555"`, `to="+1 619 555 0100"`, `to="0123"` each give a label containing `a contact` and no digit run of 3 or more anywhere in label, summary or detail; same for `place_call`).
  - `test_phone_tool_display_ignores_result_output` (result output holds `{"number": "6195550100", "secret": "xyz"}`; none of it appears in label, summary or detail).
  - `test_unknown_tool_gets_generic_label` (`Used \`mystery\``).
  - `test_item_state_for_maps_statuses` (`ok`->done, `denied` with decision `denied`->skipped, `error`/`unavailable`/`timeout`->failed, a `denied` with no decision -> failed).
  - `test_declined_call_summary_is_declined`.
  - `test_every_declared_tool_has_a_display_or_falls_back` over `TOOL_REGISTRY`.
- [ ] **Step 2: Run, expect FAIL. Step 3: implement** (names above, `recipient_phrase` uses `re.search(r"\d{3,}", ...)`). **Step 4: tools.md** documents the contract (read only status and arguments for phone tools; the digit rule). **Step 5: PASS, Python gate, commit** `feat(orchestrator): per-tool activity display functions`.

### Task 5: Confirmation-wait hook through the dispatcher

**Files:**
- Modify: `server/orchestrator/src/orchestrator/model/types.py` (`ToolDispatcher.dispatch`, L344), `tool_dispatch.py` (`ToolChannel.invoke`, `SidecarToolDispatcher.dispatch`), `tools_channel.py` (`SidecarControlChannel.invoke` L376, `_reader_loop` L633); every test fake of `dispatch` and `invoke` (`grep -n "def dispatch\|def invoke" tests/*.py`, 13 sites)
- Test: `tests/test_tools_channel.py`, `tests/test_tool_dispatch.py`

**Interfaces:**
- Produces: optional keyword `on_confirm_wait: Callable[[], None] | None = None` on `ToolDispatcher.dispatch`, `ToolChannel.invoke` and the sidecar implementations. The callback is called at most once per call, synchronously from the channel reader, when the first `tool.confirm_request` for that call arrives; it must not block.

- [ ] **Step 1: Failing tests:** `test_invoke_calls_on_confirm_wait_once_when_confirm_request_arrives` (two confirm frames for one call give one callback), `test_invoke_without_confirmation_never_calls_on_confirm_wait`, `test_dispatcher_forwards_on_confirm_wait_to_the_channel`, `test_server_tool_dispatch_accepts_and_ignores_on_confirm_wait`.
- [ ] **Step 2: Run, FAIL. Step 3: implement,** store the callback on the pending-call record; update every fake to accept the kwarg. **Step 4: PASS, Python gate, commit** `feat(orchestrator): report a confirmation wait from the tool channel`.

### Task 6: Loop emits tool activity

**Files:**
- Modify: `server/orchestrator/src/orchestrator/agent.py` (`run_agent_turn` L522, tool loop L610-658, `_dispatch_call` L789, template path L648-658), `docs/specs/agent-loop.md` (8.1 and 8.2: activity emission)
- Test: `server/orchestrator/tests/test_agent_activity.py`

**Interfaces:**
- Consumes: Tasks 3, 4, 5.
- Produces: `run_agent_turn(..., clock: Callable[[], float] = time.time)`; the loop yields `ActivityUpdate` items. For each call: before dispatch a `running` item (`kind="tool"`, `tool=name`, `id=tool_item_id(step, next_index)`, label from `display_for(call, None)`); after dispatch the same id settled via `item_state_for` and `display_for(call, result)`. A confirmation wait yields the same id `running` with label `"Waiting for your confirmation"` (via Task 5's callback and an `asyncio.Queue` the loop drains while the dispatch task is pending, so the wait item is yielded without waiting for dispatch to return). A ledger `recall` hit (reused) yields one settled item (`done` with the recomputed summary), never a running one. Unknown-tool and invalid-argument branches yield one `failed` item. The template fast-reply path (L648-658) yields its call's items too.

- [ ] **Step 1: Failing tests** (`test_agent_activity.py`, `ScriptedModelClient` plus a fake dispatcher):
  - `test_tool_call_yields_running_then_done_with_same_id` (`tool_0_0`, states `running` then `done`, summary set, `ended_at >= started_at`).
  - `test_second_round_call_id_uses_round_and_global_index` (`tool_1_1`).
  - `test_activity_precedes_the_followup_text` and `test_content_deltas_are_not_delayed_by_a_pending_dispatch` (a dispatcher that blocks on an event; text from the prior round was already yielded).
  - `test_confirmation_wait_shows_running_with_waiting_label` (fake dispatcher invokes `on_confirm_wait`, loop yields `label == "Waiting for your confirmation"` with state `running` before dispatch returns, then settles).
  - `test_declined_confirmation_settles_skipped_declined` (`state == "skipped"`, `summary == "Declined"`).
  - `test_error_result_settles_failed`.
  - `test_rerun_reusing_ledger_emits_done_once_never_running` (ledger returns recorded result; exactly one item for the id, `state == "done"`, dispatcher never called).
  - `test_template_fast_reply_turn_emits_its_tool_item`.
- [ ] **Step 2: Run, FAIL. Step 3: implement** `_dispatch_call` returns the `_Dispatched` plus the settled item, and a helper `_dispatch_with_activity(...) -> AsyncIterator[ActivityUpdate | _Dispatched]` that runs `dispatcher.dispatch(..., on_confirm_wait=queue.put_nowait)` as a task. **Step 4: agent-loop.md 8.1/8.2** gains the emission rules. **Step 5: PASS, Python gate, commit** `feat(orchestrator): agent loop emits tool activity`.

### Task 7: Loop emits context and thinking activity

**Files:**
- Modify: `server/orchestrator/src/orchestrator/agent.py`, `model/types.py` (`TurnContext.think: bool = False`), `activity.py` (`context_items`)
- Test: `server/orchestrator/tests/test_agent_activity.py`

**Interfaces:**
- Produces: `context_items(ctx: TurnContext, *, now: float) -> list[ActivityItem]` returning, already `done` and only when present: `ctx_notes` (label `"Used project notes"`, detail `ctx.project_notes`) when `ctx.project_notes` is non-empty, `ctx_memory` (label `"Recalled 2 memories"`, singular `"Recalled 1 memory"`, detail the memory texts joined by newlines) when `ctx.memories` is non-empty. The loop yields them once before the first `client.stream`. `ModelRequest.think = ctx.think` on every round. A `ThinkingDelta` opens `think_<round>` (`running`, label `"Thinking..."`) and accumulates text; the item settles to `done` (label `"Thought for 6s"`, whole seconds from `clock`, detail capped at 4000) on that round's first `TextDelta`, `ToolCallEmitted` or `Completed`. Each round has its own item.

- [ ] **Step 1: Failing tests:**
  - `test_context_items_emit_before_the_first_model_call` (event order: both context items precede `client.calls` growing; use a client that asserts none yet).
  - `test_notes_item_detail_is_the_notes_text`, `test_memory_item_label_counts_memories_and_detail_lists_them`, `test_no_context_items_when_notes_and_memories_empty`.
  - `test_context_item_is_sent_once_already_done`.
  - `test_think_flag_reaches_every_model_round` (`ctx.think=True`, tool round then answer round: both `ModelRequest.think is True`; default turn: both False).
  - `test_thinking_item_runs_then_settles_when_text_begins` (clock steps 6s: label `"Thought for 6s"`).
  - `test_thinking_item_settles_when_a_tool_call_begins_the_output`.
  - `test_each_round_gets_its_own_thinking_item` (`think_0`, `think_1`).
  - `test_5000_char_reasoning_detail_is_4000_chars`.
  - `test_no_thinking_item_when_the_model_returns_no_reasoning` (`think=True`, no `ThinkingDelta`).
  - `test_reasoning_never_enters_reply_text`.
- [ ] **Step 2-5:** run FAIL, implement, PASS, Python gate, commit `feat(orchestrator): agent loop emits context and thinking activity`.

### Task 8: `X-Sotto-Think` header

**Files:**
- Modify: `server/orchestrator/src/orchestrator/main.py` (`chat_completions` L3194; parse near L3250 beside `_check_turn_id`), `docs/specs/api.md` (7.7 header table, 9.1 error matrix row)
- Test: `server/orchestrator/tests/test_think_header.py` (mirror `tests/test_turn_id_header.py`)

**Interfaces:**
- Produces: `_check_think(raw: str | None) -> bool` raising `APIError(400, type_="invalid_request_error", param="X-Sotto-Think", code="invalid_think")`; `ctx.think = think and not voice`.

- [ ] **Step 1: Failing tests:** `test_think_values_1_true_yes_are_accepted` (parametrize `"1"`, `"true"`, `"YES"`, `" yes "`; `ctx.think is True` via the scripted client's `request.think`), `test_blank_think_header_is_absent`, `test_other_think_values_are_400_invalid_think` (`"0"`, `"false"`, `"on"`, `"2"`; body `error.code == "invalid_think"`, `param == "X-Sotto-Think"`), `test_invalid_think_has_no_side_effects` (no chat created, no message stored, model not called), `test_think_ignored_when_voice_header_set` (`request.think is False`), `test_no_header_sends_think_false`.
- [ ] **Step 2-5:** FAIL, implement, PASS, Python gate. `api.md` 7.7 documents the header (voice interaction, typed turns only), 9.1 gains the `invalid_think` row. Commit `feat(orchestrator): X-Sotto-Think request header`.

### Task 9: Store activity with the assistant message

**Files:**
- Create: `server/orchestrator/migrations/versions/<new>_message_activity.py` (`down_revision = "c6e8a0b2d4f6"`, the current head; verify with `uv run alembic heads`)
- Modify: `models.py` (`Message` ORM, L174), `store.py` (`Message` L100, `TurnReply` L127, `append_message`, in-memory impl), `sql_store.py` (`append_message` L657, `append_turn_message`, `get_turn_reply` L792, `_to_message` L1916, `record_local_turn` L723), `schemas.py` (`MessageOut` L668), `rest.py` (`_message_out` L383), `docs/specs/data-and-rest.md` (3.3, 4.7)
- Test: `tests/test_migrations.py`, `tests/test_encrypted_store.py`, `tests/test_unlock_canary.py`, `tests/test_key_rotation.py`, `tests/test_rest.py`, a new `tests/test_message_activity.py`

**Interfaces:**
- Produces: `Message.activity: list[dict[str, object]] | None = None` and `TurnReply.activity: list[dict[str, object]] | None = None` (wire-shaped dicts from `item_to_wire`); ORM column `messages.activity` as `EncryptedJSON`, nullable; `schemas.ActivityItemOut` (the nine fields) and `MessageOut.activity: list[ActivityItemOut] | None = None`; `record_local_turn` stamps the assistant message with `[served]` where the item is `{"id": "served", "kind": "served", "state": "done", "label": "Answered on the phone", ...}`.

- [ ] **Step 1: Failing tests:**
  - `test_migration_adds_nullable_messages_activity_and_round_trips` (upgrade, downgrade, upgrade; existing rows read `activity is None`).
  - `test_sealed_columns_pin_includes_messages_activity`: add `"messages.activity"` to the pinned set in `test_unlock_canary.py::test_every_sealed_column_is_probed`.
  - `test_the_rewrite_covers_every_sealed_column`: extend `_seed_all` in `test_key_rotation.py` so the seeded message carries `activity`, so rotation counts for `messages.activity` are at least 1.
  - `test_activity_is_ciphertext_at_rest_when_encryption_is_on` (`test_encrypted_store.py`).
  - `test_append_message_round_trips_activity_in_both_stores` (parametrize SQL and in-memory), `test_get_turn_reply_returns_activity`.
  - `test_list_messages_rest_returns_activity_on_assistant_messages` (the nine keys per item), `test_older_message_has_null_activity`, `test_user_message_has_no_activity`.
  - `test_record_local_turn_stamps_served_on_phone_item`.
- [ ] **Step 2: Run, FAIL. Step 3: implement** (new Alembic revision by hand, batch mode like `b3d5f7a9c1e2`; add the field everywhere `finish_reason` is copied). **Step 4: contracts:** `data-and-rest.md` 3.3 and 4.7 document `activity` (null for older and user messages; additive). Also check `mac-app/` Swift decoders and `eval/` loaders tolerate an unknown key (`grep -rn "allKeys\|forbid" mac-app server/orchestrator/src/orchestrator/eval`); add a test in `test_rest.py` only if a strict decoder exists. **Step 5: PASS, Python gate, commit** `feat(orchestrator): store and serve a turn's activity`.

### Task 10: Wire activity through the streamed turn, storage and replay

**Files:**
- Modify: `server/orchestrator/src/orchestrator/main.py` (`_run_routed_turn_once` L3786: collector creation, context emission, `_persist_assistant_message` L2956, `_replay_events` L3774, `_replay_turn` L4048), `sse.py`
- Test: `server/orchestrator/tests/test_activity_turn.py`, `tests/test_idempotent_turn.py`

**Interfaces:**
- Produces: `_persist_assistant_message(chat_id, text, finish_reason=None, *, activity: list[ActivityItem] | None = None)`; the stored list is `collector.settled(now=...)` plus `served_item(<served model tag>)` last. `_replay_events(reply: TurnReply)` yields an `ActivityUpdate` for each stored item except kind `served`, then the text. The phone draws `served` itself from the chunk `model` field.

- [ ] **Step 1: Failing tests** (`test_activity_turn.py`, real route via the ASGI client, scripted model, fake dispatcher):
  - `test_streamed_turn_stores_settled_items_with_served_last` (served label `Answered by test-model:1b on your Mac`).
  - `test_streamed_activity_ids_match_stored_ids`.
  - `test_failed_stream_never_stores_a_running_item` (model error mid-tool: stored item `state == "failed"`, summary `"Interrupted"`).
  - `test_client_disconnect_mid_tool_settles_running_items` (cancel the stream while dispatch pends).
  - `test_replay_of_stored_reply_emits_stored_items_before_content_without_served`.
  - `test_replay_does_not_duplicate_ids_the_phone_already_saw`.
  - In `test_idempotent_turn.py`: `test_rerun_with_recorded_tool_calls_streams_each_call_done_once_and_never_redispatches`.
  - `test_thinking_reasoning_is_not_stored_in_message_content` (turn with `X-Sotto-Think: 1`; stored `content` has only the reply; `thinking` item detail has the reasoning).
- [ ] **Step 2-5:** FAIL, implement (collector shared by `sse_chat_stream` and the `on_complete` closure; context items yielded from `run_agent_turn` per Task 7, so main only builds the collector), PASS, Python gate. Commit `feat(orchestrator): stream, store and replay turn activity`.

### Task 11: Non-streamed `sotto_activity`

**Files:**
- Modify: `agent.py` (`BufferedTurn` L913, `run_agent_turn_buffered` L930), `schemas.py` (`ChatCompletionResponse`), `main.py` (`_buffered_completion` L4012 and the buffered branch), `docs/specs/api.md` (8.1 fields table)
- Test: `tests/test_activity_turn.py`, `tests/test_activity_stock_client.py`, `tests/test_api_conformance.py`

**Interfaces:**
- Produces: `BufferedTurn.activity: list[ActivityItem]` (settled, default empty); `ChatCompletionResponse.sotto_activity: list[ActivityItemOut] | None = None`, omitted when the turn had no activity.

- [ ] **Step 1: Failing tests:** `test_nonstreamed_turn_returns_sotto_activity_array` (ids, states, served item last), `test_nonstreamed_turn_without_activity_omits_field`, `test_nonstreamed_replay_returns_stored_sotto_activity`, `test_openai_sdk_nonstreamed_ignores_sotto_activity` (official SDK parses the response; `choices[0].message.content` intact), and a `test_api_conformance.py` assertion that the OpenAI-required keys are unchanged.
- [ ] **Step 2-5:** FAIL, implement, PASS, Python gate, commit `feat(orchestrator): sotto_activity on non-streamed turns`.

### Task 12: Phone parses `sotto.activity`

**Files:**
- Create: `app/app/src/main/java/com/doyledit/sotto/chat/ActivityItem.kt`
- Modify: `chat/StreamEvent.kt`, `chat/ChatStreamParser.kt`
- Test: `app/app/src/test/java/com/doyledit/sotto/chat/ChatStreamParserTest.kt`

**Interfaces:**
- Produces: `enum class ActivityKind { Tool, Context, Thinking, Served, Unknown }`, `enum class ActivityState { Running, Done, Failed, Skipped, Unknown }`; `data class ActivityItem(val id: String, val kind: ActivityKind, val state: ActivityState, val label: String, val tool: String? = null, val startedAt: Double? = null, val endedAt: Double? = null, val summary: String? = null, val detail: String? = null)`; `StreamEvent.Activity(val item: ActivityItem)`; `ActivityItem.fromWire(...)` via a `@Serializable` `ActivityEventWire`; unknown kind or state decode to `Unknown`.

- [ ] **Step 1: Failing tests:** `parseLineDecodesAnActivityEvent` (the design's example JSON gives `StreamEvent.Activity` with id `act_3`... use `tool_0_0`, kind Tool, state Running, `startedAt` 1797125800.12), `parseLineDecodesASettledActivityEvent`, `servedModelIgnoresAnActivityEvent`, `unknownKindAndStateDecodeToUnknownNotNull`, `anActivityEventMissingItsIdIsIgnored` (returns null, no throw), `anActivityEventDoesNotDisturbChunkParsing` (a content line after it still gives `Delta`).
- [ ] **Step 2: Run** `cd app && ./gradlew test --tests '*ChatStreamParserTest'` FAIL. **Step 3: implement** (the activity branch runs before `decodeChunk`; `object == "sotto.activity"`). **Step 4: PASS, Android gate, headers, commit** `feat(app): parse sotto.activity stream events`.

### Task 13: Fold activity into the in-flight message

**Files:**
- Modify: `chat/ChatMessage.kt` (`activity: List<ActivityItem> = emptyList()`), `chat/ConversationUiState.kt` (`reduceStreamEvent` L160), `chat/ConversationViewModel.kt` (`sendFastPath` L297)
- Test: `ConversationReducerTest.kt`, `ConversationFastPathViewModelTest.kt`, `ConversationEdgeFallbackViewModelTest.kt`

**Interfaces:**
- Produces: `ChatMessage.activity`; `reduceStreamEvent` handles `StreamEvent.Activity` by replacing the item with the same id (first-seen order kept) on the trailing streaming message; `ServedBy(model)` upserts item id `served`, kind Served, state Done, label `"Answered by $model on your Mac"`; `ServedLocally` upserts `served` with label `"Answered on the phone"`; a fast-path message carries the same local `served` item. Constants `ActivityItem.SERVED_ID = "served"`, `ActivityItem.LOCAL_SERVED_LABEL`.

- [ ] **Step 1: Failing tests:** `activityEventAppendsToTheStreamingTurn`, `aSecondEventWithTheSameIdReplacesInPlace` (running then done, list size 1), `firstSeenOrderIsKeptAcrossReplacements`, `activityDoesNotTouchReplyContent`, `servedByAddsTheServedItemWithTheModelTag` (uses `test-model:1b`), `servedLocallyAddsAnsweredOnThePhone`, `fastPathReplyShowsOnlyTheLocalServedItem`, `phoneAnswerAfterFailedMacAttemptKeepsOnlyTheLocalServedItem` (the Mac attempt's items are dropped when `ServedLocally` arrives), `activityOnANonStreamingMessageIsIgnored`.
- [ ] **Step 2-5:** FAIL, implement, PASS, Android gate, commit `feat(app): fold activity into the streaming turn`.

### Task 14: Reopened chats show stored activity

**Files:**
- Modify: `chat/TunnelingChatsClient.kt` (`MessageWire`, `toMessage` L196)
- Test: `TunnelingChatsClientTest.kt`

**Interfaces:**
- Consumes: Task 12's `ActivityEventWire`/`ActivityItem` decoding (shared `ActivityItemWire`).
- Produces: `MessageWire.activity: List<ActivityItemWire>? = null` mapped into `ChatMessage.activity`; user messages never get any.

- [ ] **Step 1: Failing tests:** `messagesMapsActivityOntoAssistantMessages` (items including a `served` item in order), `messagesWithoutActivityHaveAnEmptyList` (older and null), `messagesDropsActivityOnUserMessages`, `messagesToleratesUnknownKindsAndStates`.
- [ ] **Step 2-5:** FAIL, implement, PASS, Android gate, commit `feat(app): load stored activity with a reopened chat`.

### Task 15: Thinking flag through the client chain

**Files:**
- Modify: `chat/ChatCompletionsClient.kt` (abstract `stream` gains `think: Boolean`; the overloads pass `false`), every implementer and decorator (`AlertingChatCompletionsClient`, `FallbackChatCompletionsClient`, `UnlockingChatCompletionsClient`, `UnpairedChatCompletionsClient`, `OnDeviceChatCompletionsClient`, `StubChatCompletionsClient`, `TunnelingChatCompletionsClient`), `chat/CompletionHttp.kt` (`completionRequest` L125), `chat/ConversationViewModel.kt` (`collectStream` L431), test fakes
- Test: `ChatBindingForwardingTest.kt` (extend), `TunnelingChatCompletionsClientTest.kt`, `FallbackChatCompletionsClientTest.kt`, `OnDeviceChatCompletionsClientTest.kt`

**Interfaces:**
- Produces: `fun stream(messages: List<ChatMessage>, voice: Boolean, turnId: String?, binding: ChatBinding?, think: Boolean): Flow<StreamEvent>`; `completionRequest(..., think: Boolean = false)` appends `X-Sotto-Think: 1` only when `think && !voice`; on-device and stub clients document that they ignore it.

- [ ] **Step 1: Failing tests:** `everyDecoratorForwardsTheThinkFlag` (one assertion per decorator, mirroring the existing binding forwarding test), `completionRequestSendsXSottoThinkWhenThinking`, `completionRequestOmitsTheThinkHeaderByDefault`, `completionRequestNeverSendsThinkOnAVoiceTurn`, `fallbackToOnDeviceIgnoresThinkSilently` (no error, answer streams), `viewModelPassesThinkFalseForVoiceSends`.
- [ ] **Step 2-5:** FAIL, implement (compile errors list every implementer; fix all), PASS, Android gate, commit `feat(app): carry the think flag to the Mac`.

### Task 16: "Think harder" toggle state and composer control

**Files:**
- Create: none
- Modify: `chat/ConversationUiState.kt` (`thinkNext: Boolean = false`, `canThink` derived), `chat/ConversationIntent.kt` (`ToggleThink`), `chat/ConversationViewModel.kt` (`onIntent`, `send`), `ui/conversation/ConversationScreen.kt` (`Composer` L442), `ui/a11y/SpokenText.kt`
- Test: `ConversationViewModelTest.kt`, `ConversationReducerTest.kt`

**Interfaces:**
- Produces: `ConversationIntent.ToggleThink`; `ConversationUiState.thinkNext`; `canThink = linkStatus != LinkStatus.Offline`; `SpokenText.THINK_HARDER = "Think harder"` plus on/off state text. Send passes `think = thinkNext && !voice`, then resets `thinkNext` to false. Disabled and cleared while `Offline`. Voice mode and the overlay never set it (the composer is hidden there; see the voice guide for composer ownership).

- [ ] **Step 1: Failing tests:** `toggleThinkFlipsTheFlag`, `typedSendPassesThinkAndResetsIt`, `voiceSendNeverPassesThink`, `toggleIsIgnoredWhileOffline`, `goingOfflineClearsTheToggle`, `thinkOffByDefaultOnANewConversation`.
- [ ] **Step 2-5:** FAIL, implement (toggle is a filter-chip style icon button beside the Send/mic controls, icon from the icon library, on/off exposed through `Semantics.kt` helpers, `enabled = canThink`), PASS, Android gate, commit `feat(app): think harder toggle for typed turns`.

### Task 17: Activity header UI

**Files:**
- Create: `ui/conversation/ActivityHeader.kt`, `ui/conversation/ActivityText.kt`
- Modify: `ui/conversation/ConversationScreen.kt` (`MessageBubble` L359), `ui/conversation/ThinkingIndicator.kt` (only shown while no activity), `ui/a11y/SpokenText.kt`
- Test: `app/app/src/test/java/com/doyledit/sotto/ui/conversation/ActivityTextTest.kt` (pure functions; the repo has no Compose test rule, so logic stays out of the composables)

**Interfaces:**
- Produces (pure, in `ActivityText.kt`): `fun headerLine(items: List<ActivityItem>, live: Boolean): String` (live: present-tense label of the latest non-served item; settled: past-tense labels joined by ", " with the served item excluded), `fun failedCount(items): Int` (`Failed` only; `Skipped` and `Unknown` excluded), `fun settledSuffix(items): String?` (`"1 failed"` or null), `fun servedLine(items): String?`, `fun elapsedText(item: ActivityItem): String?` (`"1.8s"`), `fun iconFor(item): ActivityIcon` (enum mapping kind and `Skipped` neutral), `fun urlsIn(detail: String): List<IntRange>`; `SpokenText.activityHeader(line: String, failed: Int): String`. Composable `ActivityHeader(items, live, expanded, onToggle, ...)` with `Modifier.semantics { liveRegion = LiveRegionMode.Polite }` on the header only, single line (`maxLines = 1`, ellipsis), rows with icon, label, summary, elapsed, expandable detail with tappable URLs. Expanded state is `rememberSaveable(key = index)` in the list item.
- Reply text stays below the header in the same `Column`, so a header update never shifts text already shown.

- [ ] **Step 1: Failing tests (`ActivityTextTest`):** `liveHeaderNamesTheLatestStepInPresentTense`, `settledHeaderIsPastTenseJoinedByCommas`, `settledHeaderExcludesTheServedItemAndServedLineShowsIt`, `oneFailedStepAddsOneFailedSuffix`, `skippedRowShowsDeclinedSummaryAndIsNotCounted` (`failedCount == 0`), `skippedUsesTheNeutralIcon`, `fiftyItemsStillGiveAOneLineHeaderUnder80Chars` (clipped with an ellipsis, no newline), `elapsedTextFormatsOneDecimal`, `urlsInFindsHttpAndHttpsLinks`, `noItemsMeansNoHeader`.
- [ ] **Step 2: Run FAIL, Step 3: implement,** wire `MessageBubble`: show `ThinkingIndicator` only when streaming, no content and no activity; otherwise the header above `MarkdownText`. `SpokenText` wording is pinned in `SpokenText.kt` and tested in the existing a11y test (`activityHeaderAnnouncesOnlyTheHeader`: no row text in the string).
- [ ] **Step 4: PASS, Android gate. Step 5: check on the device if available** (`app/CLAUDE.md` device notes), commit `feat(app): activity header in the conversation`.

### Task 18: Update the component guides

**Files:**
- Modify: `server/orchestrator/CLAUDE.md` (391 lines, cap 400), `app/CLAUDE.md` (396 lines, cap 400), `CLAUDE.md` only if its status list changes (it does not)
- Test: `server/orchestrator/tests/` CLAUDE.md size-cap check, and `wc -l` below

- [ ] **Step 1: Orchestrator guide.** Replace L39-42 (thinking off unconditionally) with "thinking is off unless `X-Sotto-Think` asks for it on a typed turn; the backend sends `think: true` for that request only, and `message.thinking` becomes `ThinkingDelta`, never reply text". Add one short "Activity" paragraph: `ActivityUpdate` agent event, deterministic ids, `ActivityCollector`, display functions in `tools.py` read only status and arguments for phone tools, `messages.activity` is a sealed column (pinned set), replay skips `served`. Prune to stay under 400: condense the key-rotation paragraphs (L352-391) to their invariants and drop repeated rationale already in `docs/specs/`.
- [ ] **Step 2: App guide.** Add a short "Activity" paragraph under Chat and conversation (L59-74): `StreamEvent.Activity`, replace by id, `served` drawn from `ServedBy`/`ServedLocally`, `ChatCompletionsClient.stream` now carries `think`, the Think harder toggle never reaches voice or the overlay, labels never logged. Prune to stay under 400: trim the store-key rotation prose (L339-395) to current behavior only.
- [ ] **Step 3: Verify** `wc -l CLAUDE.md server/orchestrator/CLAUDE.md app/CLAUDE.md` (each under its cap) and no em dashes (a grep for the U+2014 character over those files finds nothing), run the Python gate (the `CLAUDE.md updated` check test) and commit `docs: record agent activity in the component guides`.

---

## Self-review notes

- Spec coverage: wire shape and limits (3), ids (3, 4, 6, 7), tool emission with confirmation wait, skipped, replay (5, 6, 10), context and thinking (7), served stored and phone-drawn (9, 10, 13), header and 400 (8), storage, sealing, migration, REST (9), non-streamed (11), phone parse, fold, history, toggle, UI (12 to 17), contract reversals agent-loop section 4 and api.md 8.3 (2, 3), openai SDK test (3, 11), digit rule test (4), docs (18).
- Types are consistent: `ActivityItem` (Python in `model/types.py`, Kotlin in `chat/ActivityItem.kt`), `ActivityCollector.settled(*, now)`, `tool_item_id(round, index)`, `ToolLabels`, `on_confirm_wait`.
- Decisions the plan makes that the design left open: stored `served` item for phone-answered turns is stamped by the Mac in `record_local_turn` (no outbox wire change); replay omits the stored `served` item; unknown kind/state decode to `Unknown` on the phone; the abstract `stream` gains a required `think` parameter.
