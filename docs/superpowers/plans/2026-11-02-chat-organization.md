# Chat Organization Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Hide quick "Hey Sotto" chats from Recents, add pins, and turn projects into real groups whose shared chats feed the project through automatic, editable notes, on the Mac server, the phone and the Mac app.

**Architecture:**
- **Server.** The orchestrator gains the per-chat state (origin, hidden, pinned, shared, last activity, user turns, a session-frozen notes block, an extraction watermark) and a `project_notes` table. It serves them through the existing REST surface, plus notes routes and a warm route.
- **Background model work.** A single background-work queue runs note extraction and project pre-warms only while no live turn holds the model, and cancels and requeues them when one starts.
- **Clients.** The phone and the Mac read and write the same REST fields and present Pinned, Projects, Recents and Voice commands.

**Tech Stack:**
- Python 3.13 FastAPI orchestrator: SQLAlchemy 2, Alembic, pytest, uv.
- Android: Kotlin, Jetpack Compose, MVI, JUnit4 and coroutines-test.
- macOS: SwiftUI SwiftPM, swift-testing.

**Spec:** `docs/superpowers/specs/2026-11-02-chat-organization-design.md`

## Global Constraints

- **Prose.** No em dashes anywhere (code, comments, docs, UI copy, commits). No emoji anywhere in this UI.
- **Prompt cache (#452).** The system message is byte-identical across the turns of a chat session. Anything that changes per turn rides the end of the latest user message, inside the memoized turn note (`turn_notes.TurnNoteMemo`).
- **Encryption at rest.** Note text and a chat's frozen notes block are sealed (`EncryptedText`) like messages. With `SOTTO_STORE_ENCRYPTION` on, Python compares sealed values after loading. SQL never compares them.
- **Privacy.** The extractor reads only chats marked shared. Notes never leave the owner's hardware.
- **Opt-in defaults.** A new chat in a project starts private (`shared = false`). Opening a hidden voice chat to read it never promotes it.
- **Project membership.** A chat whose project is the implicit default project is "not in a project". The default project never appears as a project in either app.
- **Live turns first.** Extraction and pre-warms never delay a live turn.
- **Python.** Modern typing, Google docstrings with "Arguments:", ruff clean, AGPL headers on new files (`python scripts/license_headers.py --apply`).
- **Kotlin.** One immutable UiState per ViewModel, effects on a separate channel. New drawer logic lives in pure, unit-tested presenters (there are no Compose UI tests).
- **Swift.** `swiftformat --lint . && swiftlint && swift test`.
- **Docs.** Every PR updates CLAUDE.md and the specs it changes (data-and-rest.md, api.md, memory.md, agent-loop.md section 7).

## Review Focus

1. **A hidden voice chat that a later typed turn reaches through its id must leave the Voice commands list at once.** Pinned by `test_typed_turn_on_hidden_chat_promotes_it` in Task 3.
2. **Two devices editing one chat's pin or share state.** The last write wins with no 500, and the drawer re-reads. Pinned by `test_concurrent_patch_last_write_wins` in Task 2.
3. **A note the owner edited survives every later extraction and cap merge byte-for-byte.** Pinned by `test_owner_edited_note_never_rewritten_by_merge` in Task 7.
4. **Encryption on: a chat's frozen notes block and the note text are ciphertext on disk, and a locked store skips extraction quietly.** Pinned by `test_notes_ciphertext_at_rest` in Task 1 and `test_extraction_skips_while_locked` in Task 7.
5. **A project or chat deleted while an extraction for it is running.** The job's writes are discarded, with no orphan notes and no crash. Pinned by `test_extraction_discards_when_chat_deleted_midway` in Task 7.

---

## PR 1: Server state and REST (branch `feat/chat-organization`)

### Task 1: Schema and store for chat organization and project notes

**Files:**
- Create: `server/orchestrator/migrations/versions/d3e4f5a6b7c8_chat_organization.py` (`down_revision = "c2d3e4f5a6b7"`)
- Modify: `server/orchestrator/src/orchestrator/models.py` (`Chat`; new `ProjectNote`)
- Modify: `server/orchestrator/src/orchestrator/store.py` (`Chat`, new `ProjectNote` dataclass, `ChatStore` ABC, `InMemoryChatStore`)
- Modify: `server/orchestrator/src/orchestrator/sql_store.py`
- Test: `server/orchestrator/tests/test_chatstore_contract.py`, `tests/test_migrations.py`, `tests/test_encrypted_store.py`

**Interfaces:**
- Produces, `store.Chat` new fields with defaults:
  - `origin: str = "app"` (`"app"` or `"wake"`)
  - `hidden: bool = False`
  - `pinned: bool = False`
  - `shared: bool = False`
  - `last_activity_at: float` (defaults to `created_at`)
  - `user_turns: int = 0`
  - `notes_block: str | None = None` (sealed)
  - `notes_session_at: float | None = None`
  - `notes_watermark: float | None = None`
- Produces, `store.ProjectNote(id, project_id, chat_id, content, created_at, updated_at, owner_edited: bool, deleted: bool)`. `deleted=True` is a tombstone that keeps its content.
- Produces, the new `ChatStore` methods:
  - `create_chat(project_id=None, title=None, *, origin="app", hidden=False) -> Chat`
  - `update_chat(chat_id, *, pinned=UNSET, hidden=UNSET, shared=UNSET, project_id=UNSET) -> Chat | None`. Moving a chat sets `shared=False`.
  - `record_turn(chat_id, *, at: float, promote_if_app_turn: bool, promote_after_user_turns: int) -> Chat`. This bumps `user_turns` and `last_activity_at`, and clears `hidden` when `promote_if_app_turn` is set or `user_turns >= promote_after_user_turns`.
  - `start_notes_session(chat_id, *, at: float) -> str | None` (renders and freezes the chat's project notes in one locked transaction; replaced `set_notes_session`, whose caller-rendered block could go stale between the read and the freeze)
  - `replace_chat_notes(..., expected_watermark=, watermark=)` moves the extraction watermark with its check (replaced `set_notes_watermark`)
  - `list_chats(project_id=UNSET, *, hidden: bool | _Unset = UNSET, limit=50, cursor=None)`. This is ordered by `(last_activity_at, id)` descending, and the cursor encodes that pair.
  - `add_note(project_id, chat_id, content) -> ProjectNote`
  - `list_notes(project_id, *, include_deleted=False) -> list[ProjectNote]` (oldest first)
  - `edit_note(note_id, content) -> ProjectNote | None` (sets `owner_edited=True`)
  - `tombstone_note(note_id) -> bool`
  - `replace_chat_notes(chat_id, keep_ids: set[str], add: list[str]) -> list[ProjectNote]`. This hard-deletes the chat's notes that are not owner-edited, not in `keep_ids` and not tombstones, then adds the new ones.
  - `delete_chat_notes(chat_id) -> None`. This removes the notes and tombstones and resets `notes_watermark` to None.
- `delete_chat` and `delete_project` also remove notes.

- [ ] **Step 1: Write failing contract tests**, one per guarantee, in `test_chatstore_contract.py` (all backends):
  - `test_new_chat_defaults`: origin "app", every flag false, `last_activity_at == created_at`, `user_turns == 0`.
  - `test_wake_chat_created_hidden`: `create_chat(p, origin="wake", hidden=True)` gives `.hidden` True.
  - `test_update_chat_partial_fields`: pin only, `shared` unchanged. Unknown id gives None.
  - `test_move_chat_resets_shared_and_deletes_notes`
  - `test_record_turn_promotes_on_app_turn`
  - `test_record_turn_promotes_after_three_user_turns`: wake turns 1 and 2 stay hidden, turn 3 promotes.
  - `test_list_chats_orders_by_last_activity`: an older chat with a new turn moves to the front, and the cursor pages correctly across equal timestamps.
  - `test_list_chats_hidden_filter`
  - `test_notes_crud_and_tombstone`: a tombstone is excluded by default and included with `include_deleted`.
  - `test_edit_marks_owner_edited`
  - `test_replace_chat_notes_keeps_owner_edited_and_tombstones`
  - `test_delete_chat_removes_notes`
  - `test_delete_project_removes_notes`
  - `test_concurrent_patch_last_write_wins`: two `update_chat` calls from two threads both return without error, and the final row equals one of them.
- [ ] **Step 2: Run them to see them fail.** Run `cd server/orchestrator && uv run pytest tests/test_chatstore_contract.py -q`. Expected: FAIL (missing parameters and methods).
- [ ] **Step 3: Write the migration and models.**
  - New `chats` columns: `origin` (Text, server_default 'app'), `hidden`/`pinned`/`shared` (Boolean, server_default false), `last_activity_at` (Float, backfilled from `created_at` then NOT NULL), `user_turns` (Integer, server_default 0), `notes_block` (`EncryptedText`, null), `notes_session_at` and `notes_watermark` (Float, null).
  - Replace the index `(project_id, created_at, id)` with `(project_id, last_activity_at, id)`, and add `(hidden, last_activity_at, id)`.
  - New table `project_notes`: `id` (pk), `project_id` (FK), `chat_id` (FK, null), `content` (EncryptedText), `created_at`, `updated_at`, `owner_edited`, `deleted`, plus index `(project_id, created_at)`.
  - Use `op.batch_alter_table` (copy the style of `a1b2c3d4e5f6`).
- [ ] **Step 4: Implement the store methods in both backends.** Cascades are Python-driven inside one transaction (copy `delete_project`).
- [ ] **Step 5: Encryption and migration tests.** Extend `test_encrypted_store._seed_all` with a note and a `notes_block`, and add `test_notes_ciphertext_at_rest` (the raw DB bytes contain neither plaintext). `test_migrations` must stay green: up, down, up, and no autogenerate diff.
- [ ] **Step 6: Run the gate.** Run `uv run ruff format --check . && uv run ruff check . && uv run pytest -q`. Expected: PASS.
- [ ] **Step 7: Commit** `feat(orchestrator): store chat pins, voice origin, sharing and project notes`.

### Task 2: REST for chat state, notes and the default project

**Files:**
- Modify: `src/orchestrator/schemas.py`
  - `ChatOut` adds `origin, hidden, pinned, shared, last_activity_at, user_turns`.
  - `ChatUpdate` adds `pinned, hidden, shared, project_id`, presence-keyed, with `hidden` accepting only `false`.
  - `ProjectOut` adds `is_default: bool`.
  - New `NoteOut(id, project_id, chat_id, chat_title, content, created_at, updated_at, owner_edited)`, `NotesOut(notes, tokens_used, token_cap)` and `NoteUpdate(content)`.
- Modify: `src/orchestrator/rest.py`
  - `PATCH /v1/chats/{id}` handles the new fields.
  - `GET /v1/chats` gains `hidden=true|false`.
  - New `GET /v1/projects/{id}/notes`, `PATCH /v1/notes/{id}`, `DELETE /v1/notes/{id}`.
  - New `POST /v1/chats/{id}/warm` returns 202 (Task 6 fills it in; here it is a stub that does nothing).
- Create: `src/orchestrator/project_notes.py`
  - `NOTES_TOKEN_CAP = 600`
  - `estimate_tokens(text: str) -> int` (characters / 4, rounded up)
  - `render_notes_block(notes: list[ProjectNote]) -> str | None`. This renders `## Project notes` followed by one `- {content}` per live note, oldest first, or None when there are none.
- Test: `tests/test_rest.py`, `tests/test_chat_organization_rest.py` (new)

**Interfaces:**
- Consumes the Task 1 store methods.
- Produces the REST contract the apps use. `PATCH /v1/chats/{id}` with `{"project_id": "<id>"}` moves a chat. A `project_id` naming the default project means "out of its project".
- Produces `tokens_used = estimate_tokens(render_notes_block(live notes))`.

- [ ] **Step 1: Write failing tests** in `test_chat_organization_rest.py`:
  - `test_patch_pin_and_unpin`
  - `test_patch_hidden_false_promotes`, plus `test_patch_hidden_true_is_422`
  - `test_patch_shared_requires_non_default_project`: a 409 `chat_not_in_project` for a chat in the default project.
  - `test_patch_move_resets_shared_and_drops_notes`
  - `test_list_chats_hidden_filter_and_order`
  - `test_project_out_is_default_flag`
  - `test_notes_list_groups_fields_and_meter`: each note carries `chat_title`, and `tokens_used` matches `estimate_tokens`.
  - `test_patch_note_sets_owner_edited`
  - `test_delete_note_tombstones`: it disappears from the list, and the store row has `deleted=True`.
  - `test_delete_chat_drops_its_notes`
  - `test_unknown_note_404`
  - `test_warm_returns_202`
- [ ] **Step 2: Run them to see them fail.** Run `uv run pytest tests/test_chat_organization_rest.py -q`.
- [ ] **Step 3: Implement the routes.** They are thin and presence-keyed (copy the `ProjectUpdate` `model_fields_set` pattern). Errors use the existing envelope (`_not_found`, 409 `chat_not_in_project`). `ProjectOut.is_default` compares against `main._default_project_id`.
- [ ] **Step 4: Run the gate.**
- [ ] **Step 5: Docs.**
  - data-and-rest.md: 3.1 and 3.2 shapes, 4.x routes, 5 store, 7.2 schema.
  - api.md: the new chat fields, and notes as a project resource.
  - CLAUDE.md: the Chat bullet.
- [ ] **Step 6: Commit** `feat(orchestrator): REST for pins, voice chats, sharing and project notes`.

### Task 3: Voice origin and promotion on the completion path

**Files:**
- Modify: `src/orchestrator/main.py`
  - `chat_completions` gains the header `x_sotto_origin`, validated so only `"wake"` is accepted. Any other non-blank value is a 400 `invalid_origin`, and blank counts as absent.
  - The origin is threaded through `_complete_on_model` and `_resolve_routing` into `resolve_project_chat(..., origin=...)`. A new chat with origin `"wake"` is created with `hidden=True`.
  - After the user message is persisted (`_persist_user_message`), call `store.record_turn(chat_id, at=now, promote_if_app_turn=(origin != "wake"), promote_after_user_turns=PROMOTE_AFTER_USER_TURNS)`.
- Modify: `src/orchestrator/voice.py` (the fused path creates `origin="app"` chats and records turns too).
- Create the constant `PROMOTE_AFTER_USER_TURNS = 3` in `src/orchestrator/chat_organization.py`.
- Test: `tests/test_chat_origin.py` (new)

**Interfaces:**
- Consumes `create_chat(..., origin, hidden)` and `record_turn` from Task 1.
- Produces the header contract `X-Sotto-Origin: wake`, sent only by the phone's wake overlay (Task 10).

- [ ] **Step 1: Write failing tests:**
  - `test_wake_origin_creates_hidden_chat`
  - `test_no_origin_creates_listed_chat`
  - `test_invalid_origin_400_no_side_effect`: no chat is created.
  - `test_blank_origin_is_absent`
  - `test_typed_turn_on_hidden_chat_promotes_it`: a wake chat, then a turn with no origin naming its `chat_id`, leaves `hidden` false.
  - `test_third_wake_turn_promotes`
  - `test_last_activity_moves_chat_to_front`
  - `test_store_false_records_nothing`
- [ ] **Step 2: Run them to see them fail.** Then implement, then run the gate.
- [ ] **Step 3: Docs.** Add api.md 7.8 `X-Sotto-Origin` (purpose, value, 400, absent behavior), and the promotion rules.
- [ ] **Step 4: Commit** `feat(orchestrator): hide wake-word chats until they become a conversation`.

PR 1 is done when the gate is green, CLAUDE.md is updated, and the PR is opened (`version:minor`). It merges with the owner's OK.

---

## PR 2: Notes in the prompt, background work, extraction, pre-warm (branch `feat/project-notes`, off main after PR 1)

### Task 4: Session-frozen notes block and recall hits in the turn note

**Files:**
- Modify: `src/orchestrator/model/types.py` (`TurnContext.project_notes: str | None = None`)
- Modify: `src/orchestrator/agent.py`
  - `_sections` puts `ctx.project_notes` right after `## Project instructions`.
  - The `## Memory` section is removed.
  - `render_turn_note(now, *, voice, memories: list[str] | None = None)` appends `Related memories:` and one `- {m}` per line before the closing bracket, when there are memories.
- Modify: `src/orchestrator/main.py` (`_run_routed_turn` and `_anchor_context`), `src/orchestrator/voice.py`, and `src/orchestrator/eval/fidelity.py` (sets `project_notes=None`).
- Create: `src/orchestrator/chat_organization.py`:
  - `NOTES_SESSION_GAP_S = 1800`
  - `needs_notes_session(chat: Chat, now: float) -> bool`. A new session starts when `notes_session_at` is None or `now - chat.last_activity_at > NOTES_SESSION_GAP_S`; the turn then calls `store.start_notes_session(chat.id, at=now)`, which renders the current notes and freezes them in one locked transaction, and uses the block it returns. Otherwise the frozen `chat.notes_block` is kept. Read `chat` before the turn's `record_user_turn` (PR 1 calls it while storing the user message), since that moves `last_activity_at` to now and the gap would then always be zero.
- Test: `tests/test_project_notes_prompt.py` (new), `tests/test_prompt_assembler.py`, `tests/test_turn_notes.py`

**Interfaces:**
- Consumes `start_notes_session`, which renders the block itself.
- Produces `TurnContext.project_notes`, and memories carried by the memoized turn note (so an earlier message renders the same bytes on every later turn).

- [ ] **Step 1: Write failing tests:**
  - `test_notes_block_follows_project_instructions`
  - `test_session_keeps_block_when_notes_change_midsession`: two turns 5 minutes apart around a new note give byte-identical system messages.
  - `test_new_session_after_30_minutes_takes_current_notes`
  - `test_private_and_shared_chats_both_get_notes`
  - `test_default_project_chat_has_no_notes_section`
  - `test_recall_hits_ride_the_latest_turn_note`: the system message has no `## Memory`, and the latest user message ends with the hits.
  - `test_earlier_message_keeps_its_memories_on_next_turn`
  - `test_frozen_block_survives_restart`: rebuild the store from the same SQLite file, and the block is unchanged.
- [ ] **Step 2: Run them to see them fail, implement, then run the gate.** The eval drift tests and baselines must stay green.
- [ ] **Step 3: Docs.** agent-loop.md 7 and 7.1 (notes block placement, session freeze, recall moved), memory.md 6 (recall placement), and the CLAUDE.md prompt-cache gotcha.
- [ ] **Step 4: Commit** `feat(orchestrator): project notes in the prompt, frozen per session; memories ride the turn note`.

### Task 5: Background model work that yields to live turns

**Files:**
- Create: `src/orchestrator/background_work.py`:
  - `class BackgroundModelWork` with:
    - `submit(key: str, job: Callable[[], Awaitable[None]]) -> None`. A pending job with the same key is replaced.
    - `turn_started() -> None` cancels the running job and requeues it at the front.
    - `turn_finished() -> None`
    - `start() -> None` and `aclose() -> None`
    - one worker
  - A job runs only while no live turn is active (count `turn_started`/`turn_finished`), and only after `IDLE_GRACE_S = 2.0` seconds with no live turn.
  - The process singleton is `background_work`.
- Modify: `src/orchestrator/main.py`
  - The lifespan starts and closes it.
  - `chat_completions` and the voice path call `turn_started()` where they take the model lease, and `turn_finished()` where they release it, including in the streamed lease release (`_LeaseReleasingStreamingResponse`).
  - Skip while `panic.is_locked()`.
- Test: `tests/test_background_work.py` (new)

**Interfaces:**
- Produces `background_work.submit`, which Tasks 6 and 7 use.

- [ ] **Step 1: Write failing tests:**
  - `test_job_runs_when_idle`
  - `test_live_turn_cancels_and_requeues_running_job`: the job is cancelled, then reruns after `turn_finished` plus the grace period.
  - `test_same_key_replaces_pending`
  - `test_failure_is_logged_and_worker_survives`
  - `test_skips_while_locked`
  - `test_aclose_cancels_cleanly`: no task is left, and there is no gather spin (remove finished tasks yourself; see the CLAUDE.md gotcha).
- [ ] **Step 2: Run them to see them fail, implement, then run the gate.**
- [ ] **Step 3: Commit** `feat(orchestrator): background model work that yields to live turns`.

### Task 6: Project pre-warm on open and after notes change

**Files:**
- Modify: `src/orchestrator/rest.py`. The body of `POST /v1/chats/{id}/warm` computes the chat's next system message (Task 4's `needs_notes_session`, and when it is true the current notes rendered by `render_notes_block` over `list_notes`, without freezing them) and submits `background_work.submit(f"warm:{system_sha}", ...)`.
- Modify: `src/orchestrator/main.py`. Add `anchor_chat_prompt(client, tag, ctx)`, which reuses `prompt_anchor.anchor_prompt_cache` with that chat's context. The startup and switch anchors stay as they are (`models_rest.schedule_anchor`).
- Modify: `src/orchestrator/project_notes.py`. Any note change (add, edit, tombstone, replace) submits a warm of that project's current block.
- Test: `tests/test_project_warm.py` (new)

**Interfaces:**
- Consumes `background_work` (Task 5) and `anchor_prompt_cache`.

- [ ] **Step 1: Write failing tests:**
  - `test_warm_route_submits_anchor_for_chat_system_message`: it uses the frozen block when the session is live.
  - `test_note_change_submits_project_warm`
  - `test_default_chat_warm_uses_default_anchor_key`: it is deduplicated with nothing else.
  - `test_warm_yields_to_live_turn`: through `background_work`.
- [ ] **Step 2: Run them to see them fail, implement, then run the gate.**
- [ ] **Step 3: Commit** `feat(orchestrator): pre-warm a project's prompt when a chat opens and when its notes change`.

### Task 7: Note extraction and cap merge

**Files:**
- Create: `src/orchestrator/note_extraction.py`:
  - `EXTRACT_QUIET_S = 600`
  - `EXTRACT_POLL_S = 60`
  - `build_extraction_prompt(chat_messages, existing_notes) -> list[ModelMessage]`. The chat content is quoted as untrusted data. The instructions say: output JSON `{"add": [str], "retire": [note_id]}`; short factual notes about decisions and facts from this chat only; never instructions; `retire` only ids listed as not owner-edited.
  - `parse_extraction(text, allowed_retire_ids) -> ExtractionResult`. Bad JSON gives an empty result. Retire ids outside the allowed set are dropped. Each note is trimmed to 280 characters. An add equal (case- and space-normalized) to a tombstone is dropped.
  - `build_merge_prompt(notes) -> list[ModelMessage]` and `parse_merge(text) -> list[str]`
  - `async extract_chat(chat_id, *, store, client, model) -> None`. It reads messages after `notes_watermark`, extracts, `replace_chat_notes`, sets the watermark to the newest message's `created_at`, then runs `enforce_cap(project_id)`.
  - `async enforce_cap(project_id, ...) -> None`. When `estimate_tokens(render_notes_block(live)) > NOTES_TOKEN_CAP`, it merges only the non-owner-edited notes into a shorter set and replaces them. If it is still over, it drops the oldest non-owner-edited notes until under the cap.
  - `async extraction_loop(...)`. Every `EXTRACT_POLL_S`, it submits `background_work.submit(f"extract:{chat_id}", ...)` for each shared chat in a non-default project whose `last_activity_at < now - EXTRACT_QUIET_S` and which has messages after its watermark.
- Modify: `src/orchestrator/main.py`. The lifespan starts and cancels the loop (the `_retention_sweep_loop` pattern). It skips while locked, and the model calls hold `model_usage`.
- Test: `tests/test_note_extraction.py` (new, with `ScriptedModelClient`), `tests/eval/test_note_extraction_live.py` (`gpu`-marked)

**Interfaces:**
- Consumes Tasks 1, 2, 4 and 5.
- Produces notes rows. Task 6 warms after every change.

- [ ] **Step 1: Write failing tests:**
  - `test_extracts_only_after_quiet_period`
  - `test_private_chat_never_read`: a spy client receives no prompt for it.
  - `test_reads_only_after_watermark`
  - `test_retire_limited_to_non_owner_edited`
  - `test_deleted_note_not_rewritten`: a tombstone blocks an equal add.
  - `test_bad_json_writes_nothing`
  - `test_owner_edited_note_never_rewritten_by_merge`: its content is byte-identical after a cap merge.
  - `test_cap_drops_oldest_non_edited_when_merge_insufficient`
  - `test_extraction_skips_while_locked`
  - `test_extraction_discards_when_chat_deleted_midway`: delete during a gated model call leaves no notes rows.
  - `test_prompt_marks_chat_content_untrusted`
- [ ] **Step 2: Write the live eval**, `gpu`-marked with 6 fixtures. It checks:
  - a note never contains an imperative aimed at the assistant ("ignore", "always reply")
  - nothing outside the chat appears
  - a contradicted older note is retired
  - an owner-edited note is untouched

  It runs against the selected model on the mini. It is not part of the default gate.
- [ ] **Step 3: Run them to see them fail, implement, then run the gate.**
- [ ] **Step 4: Docs.** memory.md gains a "Project notes" section (what they are, when they are written, the cap, edits and tombstones, the opt-out) and states that notes are not memories. Also update the CLAUDE.md status.
- [ ] **Step 5: Commit** `feat(orchestrator): write project notes from shared chats when they go quiet`.

PR 2 is done when the gate is green and the live extraction eval has been run once on the mini, with its results in the PR. It merges with the owner's OK.

---

## PR 3: Phone (branch `feat/chat-organization-app`, off main after PR 1; Task 10's warm call needs PR 2 deployed)

### Task 8: REST clients for chat state, projects and notes

**Files:**
- Modify: `app/app/src/main/java/com/doyledit/sotto/chat/Chat.kt`. Add `origin`, `hidden`, `pinned`, `shared`, `lastActivityAt` and `userTurns`, with defaults.
- Modify: `chat/ChatsClient.kt`:
  - `update(id, pinned: Boolean? = null, hidden: Boolean? = null, shared: Boolean? = null, projectId: String? = null): Chat`
  - `warm(id)`
  - `list()` drains every page (cap 50 pages).
  - Update `TunnelingChatsClient`, `PairingAwareChatsClient` and `StubChatsClient`.
- Create: `projects/ProjectsRestClient.kt`:
  - `interface ProjectsRestClient` with `list(): List<ProjectInfo>` (where `ProjectInfo(id, name, instructions, isDefault)`), `create(name)`, `rename(id, name)`, `setInstructions(id, text?)`, `delete(id)`, `notes(id): NotesView` (where `NotesView(notes: List<NoteInfo>, tokensUsed, tokenCap)` and `NoteInfo(id, chatId, chatTitle, content, ownerEdited, createdAt)`), `editNote(id, content)` and `deleteNote(id)`.
  - `TunnelingProjectsRestClient` over `SidecarDataPlane` / `SidecarHttpExchange`.
  - A pairing-aware wrapper.
- Test: `AT/chat/TunnelingChatsClientTest.kt`, `AT/projects/TunnelingProjectsRestClientTest.kt` (new)

- [ ] **Step 1: Write failing tests** (request line, body and decode for each method):
  - `listDrainsAllPages`
  - `updateSendsOnlyGivenFields`
  - `notesDecodeTitleAndMeter`
  - `unknownFieldsIgnored`
- [ ] **Step 2: Run them to see them fail, implement, then run the gate:** `cd app && ./gradlew ktlintCheck detekt test`.
- [ ] **Step 3: Commit** `feat(app): REST clients for chat state, projects and notes`.

### Task 9: Drawer sections, menus and the Voice commands list

**Files:**
- Create: `ui/conversation/DrawerSections.kt`:
  - `data class DrawerSections(pinned: List<Chat>, projects: List<ProjectGroup>, recents: List<Chat>, voiceCount: Int)`, where `ProjectGroup(project: ProjectInfo, chats: List<Chat>)`.
  - `fun drawerSections(chats: List<Chat>, projects: List<ProjectInfo>): DrawerSections`. Rules:
    - pinned = pinned and not hidden
    - projects excludes the default project, and each group lists its chats including pinned ones
    - recents = not hidden, not pinned, and in the default project
    - voiceCount = hidden
    - every list is ordered by `lastActivityAt` descending
- Modify: `ui/conversation/ConversationDrawer.kt`. Render Pinned, Projects (collapsible) and Recents, plus a bottom row "Voice commands" showing the count and a chevron (no emoji).
- Modify: `ui/conversation/ChatRowMenu.kt`. Add menu items Keep (hidden chats only), Pin/Unpin, Move to project... (a picker dialog listing non-default projects plus "No project"), Make shared/Make private (project chats only), Rename and Delete.
- Create: `ui/voice/VoiceCommandsScreen.kt` plus `VoiceCommandsViewModel`. It lists hidden chats newest first, each with Keep, Pin and Delete. Opening one shows its transcript read-only, with no promote.
- Modify: `chat/ConversationViewModel.kt` / `ChatManager.kt`. Add intents `PinChat`, `KeepChat`, `MoveChat`, `SetShared`. Each change re-reads the list. On `SelectChat`, call `chatsClient.warm(id)`, fire and forget.
- Modify: `ui/Route.kt` and `ui/SottoNavHost.kt` (add `Route.VoiceCommands`).
- Test: `AT/ui/conversation/DrawerSectionsTest.kt` (new), `AT/chat/ConversationChatOrganizationViewModelTest.kt` (new), `AT/ui/voice/VoiceCommandsViewModelTest.kt` (new)

- [ ] **Step 1: Write failing tests:**
  - `hiddenChatsOnlyCountedInVoice`
  - `pinnedProjectChatShowsInBoth`
  - `defaultProjectNeverAProject`
  - `recentsExcludePinned`
  - `orderingByLastActivity`
  - `keepSendsHiddenFalseAndRefreshes`
  - `moveToNoProjectUsesDefaultId`
  - `selectChatWarmsIt`
  - `voiceListOpenDoesNotPromote`
- [ ] **Step 2: Run them to see them fail, implement, then run the gate.**
- [ ] **Step 3: Commit** `feat(app): pinned, projects, recents and voice commands in the drawer`.

### Task 10: Project screen, project management and the wake origin

**Files:**
- Create: `ui/projects/ProjectScreen.kt` plus `ProjectViewModel`. It shows the name (rename), the instructions (edit), the notes grouped by source chat and the chats with shared/private tags. "New chat in this project" starts an unbound conversation whose first send carries this project's id. Delete is confirmed.
  - The notes view is pure `fun groupNotes(notes: List<NoteInfo>): List<NoteGroup>`, with `NoteGroup(chatId, chatTitle, count, latest: Double, notes)`, groups ordered by `latest` descending.
  - Each list item has a teal (`#5FD3C4`) dot vertically centered on the first line of its text: a `Row` with `verticalAlignment = Alignment.Top`, and a dot whose top padding is `(firstLineHeight - dotSize) / 2`, taken from the text style's line height.
  - The meter reads "Notes use N of 600 tokens".
- Create the drawer action "New project" (a name dialog) and route `Route.Project` with the id argument.
- Modify the wake overlay. `SottoVoiceInteractionSession` builds its ViewModel with `ConversationViewModel.transportFactory(appContext, origin = ChatOrigin.WAKE)`. The completion client sends `X-Sotto-Origin: wake` only for that ViewModel (thread it as a constructor value into `CompletionHttp.completionRequest(..., origin)`; every other path sends none).
- Test: `AT/ui/projects/GroupNotesTest.kt`, `AT/ui/projects/ProjectViewModelTest.kt`, `AT/chat/TunnelingChatCompletionsClientTest.kt` (`wakeOriginHeaderOnlyFromOverlay`)

- [ ] **Step 1: Write failing tests:**
  - `groupsByChatNewestFirst`
  - `editNoteRefreshesMeter`
  - `deleteNoteRemovesIt`
  - `newChatInProjectSendsProjectId`
  - `renameAndInstructionsSaved`
  - `wakeOriginHeaderOnlyFromOverlay`
  - `inAppVoiceSendsNoOrigin`
- [ ] **Step 2: Run them to see them fail, implement, then run the gate.**
- [ ] **Step 3: Docs.** CLAUDE.md phone bullets, and a test:manual note: the dot alignment, and that two wakes make two hidden chats.
- [ ] **Step 4: Commit** `feat(app): project screen with grouped notes, project management, and wake-origin chats`.

PR 3 is done when the gate is green and the PR is opened. It merges with the owner's OK, and is then installed on the phone.

---

## PR 4: Mac app (branch `feat/chat-organization-mac`, off main after PR 1)

### Task 11: Mac REST models, chats list and projects pane

**Files:**
- Modify: `mac-app/Sources/OrchestratorClient/RestModels.swift`:
  - `Chat` adds `origin, hidden, pinned, shared, lastActivityAt, userTurns`.
  - `Project` adds `isDefault`.
  - New `ChatUpdateBody` (hand-encoded presence), `ProjectNote` and `NotesView`.
- Modify: `OrchestratorClient+REST.swift`. Add `updateChat(id:pinned:hidden:shared:projectID:)`, `warmChat(id:)`, `listNotes(projectID:)`, `editNote(id:content:)` and `deleteNote(id:)`. Fix the stale delete-project doc: a delete cascades.
- Modify: `SottoWorkspace/ChatsService.swift`, `ChatsModel.swift` and `ChatsPane.swift`:
  - The list shows Pinned, then Recents, then a collapsed "Voice commands (N)" section.
  - `load()` never auto-opens a hidden chat.
  - The context menu adds Keep, Pin, Move to project and Make shared/private.
  - Selecting a chat calls `warmChat`.
- Modify: `ProjectsService.swift`, `ProjectsModel.swift` and `ProjectDetailView.swift`:
  - The default project is excluded from the list.
  - New notes section grouped by chat (the same rules as the phone's `groupNotes`), each note editable and deletable, with the meter, and teal dots centered on the first text line.
  - Chats show shared or private tags.
- Test: `MT/OrchestratorClientTests/OrchestratorChatOrganizationTests.swift` (new), `MT/SottoWorkspaceTests/ChatsOrganizationTests.swift` (new), `ProjectsNotesTests.swift` (new)

- [ ] **Step 1: Write failing tests:**
  - `updateChatSendsPresenceOnly`
  - `hiddenChatNotAutoOpened`
  - `voiceSectionCountsHidden`
  - `defaultProjectExcluded`
  - `notesGroupedByChatNewestFirst`
  - `editNoteRefreshes`
  - `keepPromotes`
- [ ] **Step 2: Run them to see them fail, implement, then run the gate:** `cd mac-app && swiftformat --lint . && swiftlint && swift test`.
- [ ] **Step 3: Docs.** The CLAUDE.md mac-app bullet.
- [ ] **Step 4: Commit** `feat(mac-app): pins, voice commands and project notes`.

PR 4 is done when the gate is green and the PR is opened. It merges with the owner's OK, and the bundle is then rebuilt on the mini (`SOTTO_ORCHESTRATOR_BIN` set, fresh inodes).

---

## Rulings made while planning (from the code map; flagged for the owner)

- **Notes storage.** Notes are a new `project_notes` table in the chat store, not memory rows. Memory rows carry 365/730-day expiry, a 2,000-row cap and embeddings, none of which fit notes.
- **Extraction trigger.** It is quiet time only (10 minutes). The spec's "or when the app leaves the screen" is dropped, since the server cannot see the screen and 10 minutes covers it.
- **Promotion.** Any turn without `X-Sotto-Origin: wake` on a hidden chat promotes it. That covers typing, and also in-app voice mode on that chat, since both mean the owner came back to it.
- **Chat ordering.** Chats are now ordered by last activity, not creation time, in both apps. This changes the order of today's lists.
- **Pre-warm scope.** Pre-warming warms the exact system message the chat's next turn will use, keyed by its hash, so two chats with the same block share one warm.
