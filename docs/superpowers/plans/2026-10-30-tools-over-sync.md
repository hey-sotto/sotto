<!--
SPDX-License-Identifier: AGPL-3.0-or-later
Copyright (C) 2026 SOTTO contributors
-->

# Tools Over Sync Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A tool the owner turns on (phone or Mac) is callable in the next turn and runs, with
high-risk actions confirmed out loud and contacts resolved on the phone.

**Architecture:** Turns resolve tools from the layered `tool_policy` table. Phone toggles reach
it as `tool_toggle` records over `sotto/sync/1`, which the sidecar now serves and the
orchestrator accepts and projects onto `tool_policy`; every Mac-side policy write goes through
the same change log. The phone keeps timestamped toggles, renders the Mac's catalog, resolves
contacts, and confirms high-risk calls by voice (card when typing). SearXNG on the mini backs
web search and weather.

**Tech Stack:** Python 3.13 / FastAPI / SQLAlchemy + Alembic (orchestrator), Rust + iroh
(sidecar), Kotlin + Compose + DataStore (app), Swift / SwiftUI (mac-app), Docker (SearXNG).

**Spec:** `docs/superpowers/specs/2026-10-30-tools-over-sync-design.md`. Current-state map with
file:line references: `/Users/<you>/projects/sotto/.superpowers/sync-tools-map.md`
(git-ignored, main checkout). Read both before any task.

## Global Constraints

- Never use em dashes anywhere (code, comments, docs, commit messages, PR text).
- Every PR updates `CLAUDE.md` (a required CI check); reconcile the Tools, Sync and
  model-management bullets with what the PR changes.
- Conventional Commits; NO co-author trailer; no mention of AI tooling. PR bodies end with
  `🤖 Generated with [Claude Code](https://claude.com/claude-code)`.
- Never commit to `main`. Each PR is its own branch off the then-current `origin/main`.
- Python: `uv`, `ruff` format + check, Google docstrings with an `Arguments:` section, modern
  typing. Swift: `swiftformat --lint . && swiftlint && swift test`. Kotlin:
  `./gradlew ktlintCheck detekt test`. Rust: `cargo fmt --check && cargo clippy --all-targets
  -- -D warnings && cargo test` (not only `--lib`).
- New files carry the AGPL header (`python scripts/license_headers.py --apply`).
- Specs in `docs/specs/` change in the same PR as the behavior (tools.md, sync.md,
  transport.md, api.md, data-and-rest.md, config-and-secrets.md as touched).
- Do not touch the mini's running services, Ollama, or launchd from a task; deployment is a
  controller step. Do not upgrade Ollama past 0.32.5.
- An Android build in a worktree needs `app/app/libs/sherpa-onnx-1.13.3.aar`,
  `app/app/src/main/jniLibs/arm64-v8a/libsotto_sidecar.so` and `app/app/src/main/assets/`
  cloned from `/Users/<you>/projects/sotto/app/app` with `cp -c` / `cp -cR`.

## Review Focus

1. A toggle flipped on the phone while the Mac is unreachable, then the link returns: the
   newest edit wins on both sides, and an older Mac edit never overwrites it (Task 16 test
   `offlineToggleWinsAfterReconnect`).
2. The sidecar restarts under a running orchestrator: the sync acceptor and the control
   channel re-attach on their own and a phone reconnects without an orchestrator restart
   (Task 12 test `test_acceptor_reattaches_after_sidecar_restart`, Task 14 test
   `test_control_reattaches_after_sidecar_restart`).
3. A peer is revoked while its sync session is live: the stream is torn down and the session
   ends without an unhandled exception (Task 8 test `revoked_peer_sync_stream_is_torn_down`,
   Task 12 test `test_session_end_on_stream_close_is_clean`).
4. The spoken confirmation hears nothing usable (recognizer error, TTS failure, barge-in, the
   overlay closed mid-question): the call is denied, never approved, and the mic is released
   (Task 19 tests `recognizerErrorDenies`, `overlayClosedMidQuestionDenies`).
5. Contact input in real shapes ("mom", "Mom ", "José", "+1 (415) 555-0123", "415.555.0123",
   an emoji in a display name): resolution is case- and accent-insensitive for names and
   normalizes numbers (Task 18 test table `resolvesRealWorldInputs`).

---

## PR 1: Mac resolver (branch `feat/tools-over-sync`, already holds the spec and this plan)

### Task 1: Per-scope policy read and row delete in the store

**Files:**
- Modify: `server/orchestrator/src/orchestrator/store.py` (near `ToolPolicy` ~114,
  `resolve_enablement` ~164, `InMemoryChatStore` tool-policy methods ~500-574)
- Modify: `server/orchestrator/src/orchestrator/sql_store.py` (~303-392)
- Test: `server/orchestrator/tests/test_chatstore_contract.py`

**Interfaces:**
- Produces:
  - `@dataclass(frozen=True) class ResolvedToolPolicy` in `store.py` with fields
    `enabled_chat: dict[str, bool]`, `enabled_project: dict[str, bool]`,
    `enabled_global: dict[str, bool]`, `confirm_chat: dict[str, ConfirmPolicy]`,
    `confirm_project: dict[str, ConfirmPolicy]`, `confirm_global: dict[str, ConfirmPolicy]`
    (a confirm map holds only rows whose `confirm` is not None).
  - `ChatStore.resolve_tool_policy(self, *, project_id: ProjectId | None = None, chat_id:
    ChatId | None = None) -> ResolvedToolPolicy` (one read; rows for other projects or chats
    excluded).
  - `ChatStore.delete_tool_policy(self, tool_name: str, scope: ToolScope, scope_id: str |
    None) -> bool` (True when a row was removed).

- [ ] **Step 1: Write the failing contract tests** (run on every backend the contract file
  already parametrizes):
  - `test_resolve_tool_policy_splits_scopes`: set global `send_sms` on with `confirm="never"`,
    project P `send_sms` off, chat C `get_battery` on, project Q `set_timer` on; assert
    `resolve_tool_policy(project_id=P, chat_id=C)` gives `enabled_global == {"send_sms": True}`,
    `enabled_project == {"send_sms": False}`, `enabled_chat == {"get_battery": True}`,
    `confirm_global == {"send_sms": "never"}`, and nothing from Q.
  - `test_delete_tool_policy_removes_only_that_row`: two rows at different scopes; delete one;
    returns True; the other remains; deleting again returns False.
- [ ] **Step 2: Run** `uv run pytest tests/test_chatstore_contract.py -k "resolve_tool_policy or delete_tool_policy" -v`; expected FAIL (AttributeError).
- [ ] **Step 3: Implement** both methods on both backends (SQL: one `SELECT` filtered to
  `scope='global' OR (scope='project' AND scope_id=:p) OR (scope='chat' AND scope_id=:c)`).
- [ ] **Step 4: Run** the same command; expected PASS.
- [ ] **Step 5: Commit** `feat(orchestrator): read tool policy per scope and delete a row`.

### Task 2: Effective tool exposure for a turn

**Files:**
- Modify: `server/orchestrator/src/orchestrator/tools.py` (replace `resolve_tools` ~712-749;
  keep `resolve_exposure` untouched for the later caps gate)
- Test: `server/orchestrator/tests/test_tools.py` (or the file that tests `resolve_tools`
  today; move its tests)

**Interfaces:**
- Consumes: `ResolvedToolPolicy` (Task 1).
- Produces: `def resolve_turn_tools(policy: ResolvedToolPolicy, *, web_search_configured:
  bool, registry: list[ToolDescriptor] | None = None) -> tuple[list[ToolSpec],
  list[ToolSpec]]` returning `(enabled, disabled)`; and `def effective_enabled(descriptor:
  ToolDescriptor, policy: ResolvedToolPolicy) -> bool`.

Rules (from the spec, section 1): narrowest scope wins (chat > project > global > off), EXCEPT
for `executor == "phone"` tools a chat- or project-scope `True` is treated as absent (inherit)
while a `False` still applies. `web_search` is withheld from both lists when
`web_search_configured` is False.

- [ ] **Step 1: Write failing tests**:
  - `test_global_on_is_callable`: global `set_timer` on -> in enabled.
  - `test_project_off_beats_global_on`: global on, project off -> in disabled.
  - `test_project_on_cannot_enable_phone_tool`: global absent, project `send_sms` on -> in
    disabled.
  - `test_project_on_enables_mac_tool`: global absent, project `web_search` on, configured ->
    enabled.
  - `test_chat_off_beats_project_on_for_mac_tool`.
  - `test_web_search_withheld_without_url`: global `web_search` on, `web_search_configured=False`
    -> in neither list.
  - `test_unavailable_descriptor_never_listed` (`knowledge_search`).
- [ ] **Step 2: Run** `uv run pytest tests/test_tools.py -k "resolve_turn_tools or effective_enabled or phone_tool or web_search_withheld" -v`; expected FAIL.
- [ ] **Step 3: Implement**; delete `resolve_tools` and update its callers' imports only as far
  as Task 3 needs (Task 3 swaps the call sites).
- [ ] **Step 4: Run** the same; expected PASS.
- [ ] **Step 5: Commit** `feat(orchestrator): resolve a turn's tools from layered policy`.

### Task 3: Turns use the resolver; tool calls stop being dropped

**Files:**
- Modify: `server/orchestrator/src/orchestrator/main.py` (~1477 and the dispatcher build
  ~642-727), `server/orchestrator/src/orchestrator/voice.py` (~828)
- Create: `server/orchestrator/src/orchestrator/turn_tools.py`
- Test: `server/orchestrator/tests/test_turn_tools.py`, plus updates to existing streaming /
  voice tests that asserted on `resolve_tools`.

**Interfaces:**
- Consumes: `ChatStore.resolve_tool_policy`, `resolve_turn_tools`.
- Produces: `def apply_turn_tools(ctx: TurnContext, store: ChatStore, *, project_id: ProjectId
  | None, chat_id: ChatId | None, peer_id: str | None, web_search_configured: bool) -> None`
  that sets `ctx.enabled_tools`, `ctx.disabled_tools`, `ctx.confirm_overrides_chat`,
  `ctx.confirm_overrides_project`, `ctx.confirm_overrides_global`, `ctx.peer_id`.

- [ ] **Step 1: Write failing tests**:
  - `test_apply_turn_tools_fills_confirm_overrides_and_peer`.
  - `test_text_turn_offers_globally_enabled_tool`: with a global `set_timer` row, a completion
    request's model call (scripted model client) receives `set_timer` among its tool schemas.
  - `test_voice_turn_offers_globally_enabled_tool` (same through the voice path).
  - `test_high_risk_never_override_reaches_dispatch`: global `send_sms` with `confirm="never"`
    -> the dispatched invoke has `requires_confirmation is False`.
- [ ] **Step 2: Run** them; expected FAIL.
- [ ] **Step 3: Implement** `apply_turn_tools` and call it at both sites (peer id from the
  `X-Sotto-Peer` header the routes already read; `web_search_configured` from
  `config.searxng_url is not None`).
- [ ] **Step 4: Run** the full suite `uv run pytest`; expected PASS.
- [ ] **Step 5: Commit** `fix(orchestrator): give turns the tools their policy enables`.

### Task 4: One persistent default project

**Files:**
- Modify: `server/orchestrator/src/orchestrator/main.py` (`_default_project` ~779-797)
- Test: `server/orchestrator/tests/test_default_project.py`

**Interfaces:** Produces `_default_project() -> Project` that returns the oldest project named
`default` (by `created_at`), creating one only when none exists.

- [ ] **Step 1: Failing tests**: `test_default_project_reuses_existing_after_restart` (create
  two `default` projects with different `created_at`, clear the in-process cache, call ->
  returns the older id, no third project created); `test_default_project_created_when_absent`.
- [ ] **Step 2: Run**; FAIL. **Step 3: Implement.** **Step 4: Run**; PASS.
- [ ] **Step 5: Commit** `fix(orchestrator): reuse the default project across restarts`.

### Task 5: Project overrides become project-scope policy rows

**Files:**
- Create: `server/orchestrator/migrations/versions/<rev>_tool_overrides_to_policy.py`
- Modify: `server/orchestrator/src/orchestrator/rest.py` (PATCH ~322, ProjectOut build),
  `sql_store.py` / `store.py` project read paths, `sync.py` project record fields if
  `tool_overrides` is emitted there
- Modify: `docs/specs/sync.md` 7.1 and 9.1, `docs/specs/data-and-rest.md` 4.11
- Test: `server/orchestrator/tests/test_project_tool_overrides.py`, migration test in the file
  that tests Alembic upgrades today

**Interfaces:** Produces `ChatStore.project_tool_overrides(project_id: ProjectId) -> dict[str,
bool]` (derived from project rows), used by `ProjectOut` and the sync `project` record.

- [ ] **Step 1: Failing tests**:
  - `test_migration_copies_overrides_into_rows` (SQLite: a project with `{"web_search": true,
    "send_sms": false}` -> two project rows; the JSON column no longer read).
  - `test_patch_overrides_writes_rows`: PATCH `{"tool_overrides": {"web_search": true}}` then
    PATCH `{"tool_overrides": {}}` -> row created then deleted; `GET` returns `{}`.
  - `test_patch_phone_tool_on_is_rejected`: PATCH `{"send_sms": true}` -> `422`
    `invalid_tool_policy` with a message that phone tools can only be turned off per project.
  - `test_project_out_overrides_are_derived`.
- [ ] **Step 2: Run**; FAIL. **Step 3: Implement** (the migration runs on both backends; keep
  the column for now, stop reading and writing it). **Step 4: Run** full suite; PASS.
- [ ] **Step 5: Commit** `refactor(orchestrator): store project tool overrides as policy rows`.

### Task 6: Read route for effective policy

**Files:**
- Modify: `server/orchestrator/src/orchestrator/rest.py`, `schemas.py`
- Modify: `docs/specs/tools.md` 4.4/4.5, `docs/specs/api.md` route table
- Test: `server/orchestrator/tests/test_tool_policy_rest.py`

**Interfaces:** Produces `GET /v1/tools/policy?scope=global|project&scope_id=<id>` returning
`{"tools": [{"name", "executor", "row": {"enabled", "confirm"} | null, "effective": bool}]}`
for every registered tool (effective as `resolve_turn_tools` would decide at that scope).

- [ ] **Step 1: Failing tests**: `test_policy_read_global_reports_rows_and_effective`;
  `test_policy_read_project_reports_inherited_effective` (global on, no project row ->
  `row: null, effective: true`); `test_policy_read_rejects_chat_scope` (`422`).
- [ ] **Step 2-4:** run FAIL, implement, run PASS.
- [ ] **Step 5: Commit** `feat(orchestrator): read effective tool policy per scope`.

### Task 7: Deployments turn tools on; mac-app shows real state

**Files:**
- Modify: `mac-app/Sources/Supervisor/ServiceSpec.swift` (orchestrator env ~211-240),
  `mac-app/Sources/Supervisor/ServiceConfiguration.swift` (or wherever
  `ServiceConfiguration` lives), the Settings pane (`SettingsPane` Model engine / Tools
  groups), the Projects pane override editor (`ToolOverrideState.swift`,
  `ProjectDetailView.swift`), `OrchestratorClient` (add the Task 6 read)
- Modify: `deploy/mac-mini/launchd/com.doyled-it.sotto.orchestrator.plist.template`,
  `deploy/mac-mini/sotto-mini.env.example`, `docs/specs/config-and-secrets.md`, `CLAUDE.md`
- Test: `mac-app/Tests/SupervisorTests/ServiceSpecTests.swift`,
  `mac-app/Tests/SottoWorkspaceTests/` (projects override and settings tests)

**Interfaces:**
- `ServiceConfiguration` gains `toolsEnabled: Bool` (default `true`, `decodeIfPresent`) and
  `searxngURL: String` (default empty = unset).
- Orchestrator env gains `SOTTO_TOOLS_ENABLED=1` when `toolsEnabled`, and `SOTTO_SEARXNG_URL`
  only when non-empty.
- Projects pane third state renders `Default (on)` / `Default (off)` from Task 6's `effective`;
  phone tools offer only Default and Off with the note "Phone tools follow the phone's
  setting; a project can only turn them off."
- Settings Tools group toggles read their state from Task 6 instead of the local echo.

- [ ] **Step 1: Failing Swift tests**: `testOrchestratorSpecSetsToolsEnabledByDefault`,
  `testEmptySearxngURLIsUnset`, `testSearxngURLIsExported`,
  `testOldSavedConfigurationDecodesWithToolsOn`, `testPhoneToolOffersOnlyDefaultAndOff`,
  `testDefaultStateShowsEffectiveValue`, `testSettingsTogglesReadServerPolicy`.
- [ ] **Step 2-4:** run FAIL (`swift test --filter ...`), implement, run the full Swift gate.
- [ ] **Step 5:** plist template and env example gain `SOTTO_TOOLS_ENABLED=1` and a commented
  `SOTTO_SEARXNG_URL`; config-and-secrets.md documents both; CLAUDE.md Tools bullet says turns
  read `tool_policy`, tools are on in both deployments, and the Projects-pane wording.
- [ ] **Step 6: Commit** `feat: turn tools on in both deployments and show real policy`.

**PR 1 done when:** all gates green; open the PR (`version:minor`), merge when green.

---

## PR 2: Sidecar sync wire (branch `feat/sidecar-sync-alpn` off main; parallel with PR 1)

### Task 8: Serve `sotto/sync/1` with the control stream's guarantees

**Files:**
- Modify: `sidecar/src/lib.rs` (~31-45), `sidecar/src/node.rs` (~289, 346, 356, 470-570,
  773-880), `sidecar/src/control.rs` (~466-561)
- Modify: `docs/specs/transport.md` 2.6 and 10
- Test: `sidecar/tests/control_local.rs`, `sidecar/tests/security_invariants.rs`, the smoke
  harness (`sidecar/src/smoke.rs`, `scripts/sidecar-smoke.sh`)

**Interfaces:**
- `pub const SYNC_ALPN: &[u8] = b"sotto/sync/1";`
- `enum AppStreamKind { Ctrl, Sync }`; `async fn handle_app_stream_incoming(&self, conn,
  kind: AppStreamKind)`; one mpsc + one attach receiver per kind.
- `control.attach` params gain optional `"alpn"` (`"sotto/ctrl/1"` default, or
  `"sotto/sync/1"`); the result echoes `"alpn"`. Any other value: error `bad_params`.
- ALPN router is an exhaustive match; unknown ALPN closes with reason `unknown_alpn`.
- An attach whose local client hits EOF while waiting returns without taking a stream.

- [ ] **Step 1: Failing tests**:
  - `unpaired_peer_on_sync_alpn_gets_nothing` (security_invariants: zero bytes reach any
    attach consumer).
  - `revoked_peer_sync_stream_is_torn_down`.
  - `attach_with_sync_alpn_receives_only_sync_streams` and the reverse for ctrl.
  - `attach_without_alpn_is_ctrl` (backward compatibility).
  - `unknown_alpn_is_closed_not_bridged` (no bytes reach the data backend).
  - `abandoned_attach_does_not_consume_next_stream`.
- [ ] **Step 2: Run** `cargo test`; expected FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** `cargo fmt --check && cargo clippy --all-targets -- -D warnings && cargo test` and `scripts/sidecar-smoke.sh`; PASS.
- [ ] **Step 5:** transport.md 2.6 documents `control.open`, `control.attach` (with `alpn`),
  and the sync ALPN; section 10 lists the constant. CLAUDE.md Sync bullet: the sidecar now
  serves the ALPN.
- [ ] **Step 6: Commit** `feat(sidecar): serve the sync protocol behind the trust check`.

**PR 2 done when:** gates green; open (`version:minor`), merge when green.

---

## PR 3: Orchestrator sync acceptor and toggle projection (branch `feat/sync-acceptor` off main after PR 1 and 2 merge)

### Task 9: Attach a sync stream through the sidecar

**Files:** Modify `server/orchestrator/src/orchestrator/sidecar/client.py` (~482-536, 699-760);
Test `server/orchestrator/tests/test_sidecar_client.py`.

**Interfaces:** `async def attach_stream(self, alpn: str, *, timeout: float | None = None) ->
SyncStream`; `class SyncStream` implementing `sync.SyncStreamLike` (`peer_device_id: str`,
`async send_frame(bytes)`, `async recv_frame() -> bytes`, `async aclose()`), framing via
`sync.write_frame` / `sync.read_frame` (8 MiB). `async def own_device_id(self) -> str` (the
sidecar hello `node_id`, hex).

- [ ] **Step 1: Failing tests** against the fake sidecar socket the client tests already use:
  `test_attach_stream_sends_alpn_and_binds_peer`, `test_sync_stream_frames_round_trip`,
  `test_sync_stream_rejects_oversize_frame`.
- [ ] **Steps 2-4:** FAIL, implement, PASS. **Step 5: Commit** `feat(orchestrator): attach sync streams from the sidecar`.

### Task 10: Harden `SyncSession` for real peers

**Files:** Modify `server/orchestrator/src/orchestrator/sync_engine.py` (~182-184, 270-280,
store calls); Test `server/orchestrator/tests/test_sync_engine.py`.

**Interfaces:** `SyncSession.__init__` gains `on_applied: Callable[[Change], Awaitable[None]] |
None = None`, called for every change applied as the winner (push results and each cascade
entry). `SyncHub.__init__` gains the same hook for `publish`.

- [ ] **Step 1: Failing tests**: `test_push_with_foreign_updated_by_is_rejected` (push_ack
  `rejected` with reason `updated_by_mismatch`, log unchanged);
  `test_on_applied_called_for_winners_and_cascades`; `test_on_applied_not_called_for_stale`;
  `test_store_calls_do_not_block_the_loop` (a store whose `apply_change` sleeps 0.2 s does
  not delay a concurrent `asyncio.sleep(0)` task by more than 50 ms).
- [ ] **Steps 2-4**, **Step 5: Commit** `fix(orchestrator): verify sync pushes against the peer`.

### Task 11: Project `tool_toggle` onto `tool_policy`

**Files:** Create `server/orchestrator/src/orchestrator/tool_projection.py`; Test
`server/orchestrator/tests/test_tool_projection.py`.

**Interfaces:**
- `async def project_change(change: Change, store: ChatStore) -> None` (non-`tool_toggle`
  changes ignored).
- `def reconcile_tool_policy(sync_store: SyncStore, store: ChatStore) -> int` (rewrites global
  and project rows from the log; returns rows written; never touches chat rows).
- `async def backfill_tool_policy(hub: SyncHub, store: ChatStore, *, mac_device_id: str) ->
  int` (publishes each global/project row with no log record, `updated_at = row.updated_at *
  1000`).

- [ ] **Step 1: Failing tests**: `test_global_upsert_projects_row` (confirm `default` -> None,
  `updated_at` ms -> s); `test_project_upsert_projects_row`; `test_delete_removes_row`;
  `test_unknown_tool_is_not_projected_and_logged`; `test_missing_project_is_skipped`;
  `test_reconcile_rewrites_from_log_and_spares_chat_rows`; `test_backfill_publishes_rows_without_log_records_once`
  (a second run publishes nothing); `test_backfill_keeps_the_15_july_rows_on` (fixture: the
  mini's 15 global rows, all `enabled`, `confirm` None -> 15 log records, all enabled).
- [ ] **Steps 2-4**, **Step 5: Commit** `feat(orchestrator): mirror synced tool toggles onto policy`.

### Task 12: The sync acceptor in the lifespan

**Files:** Create `server/orchestrator/src/orchestrator/sync_acceptor.py`; Modify `main.py`
(lifespan ~356-402, `sync_store` ~734, panic closers ~737-754); Test
`server/orchestrator/tests/test_sync_acceptor.py`.

**Interfaces:** `class SyncAcceptor` with `__init__(self, client_factory: Callable[[],
SidecarClient], sync_store: SyncStore, hub: SyncHub, chat_store: ChatStore)`, `async start()`,
`async aclose()`, `def pause()` / `def resume()` (lock). Module-level `sync_hub` in `main.py`.
Startup order: own device id (retry with backoff until the sidecar answers), backfill (Task
11), reconcile, then the attach loop.

- [ ] **Step 1: Failing tests** with a fake sidecar:
  `test_acceptor_serves_each_attached_stream`; `test_acceptor_reattaches_after_sidecar_restart`;
  `test_session_end_on_stream_close_is_clean`; `test_locked_acceptor_refuses_hello`
  (`error` frame with `message: "locked"`, stream closed); `test_shutdown_closes_sessions`;
  `test_acceptor_runs_without_tools_enabled`; `test_startup_backfills_then_reconciles`.
- [ ] **Steps 2-4**, **Step 5: Commit** `feat(orchestrator): accept phone sync sessions`.

### Task 13: Mac-side policy writes go through the log

**Files:** Modify `rest.py` (`PUT /v1/tools/policy` ~550-622, project PATCH and DELETE); Test
`server/orchestrator/tests/test_tool_policy_rest.py`, `test_projects_rest.py`.

**Interfaces:** A helper `async def publish_tool_toggle(hub: SyncHub, *, tool_name: str, scope:
"global" | "project", scope_id: str | None, enabled: bool | None, confirm: ConfirmPolicy | None
| Literal["keep"], mac_device_id: str, updated_at_ms: int | None) -> ToolPolicy | None`
(`enabled=None` publishes a delete). `PUT` with `scope: chat` keeps its direct write.

- [ ] **Step 1: Failing tests**: `test_put_global_publishes_and_projects`;
  `test_put_without_confirm_keeps_existing_confirm`; `test_put_chat_scope_writes_directly`;
  `test_patch_overrides_publishes_toggles`; `test_project_delete_tombstones_its_toggles`
  (after delete and a reconcile, no project row comes back).
- [ ] **Steps 2-4**, **Step 5: Commit** `feat(orchestrator): route policy writes through the change log`.

### Task 14: Eager control attach, newest stream per peer

**Files:** Modify `server/orchestrator/src/orchestrator/tools_channel.py` (~181, 192,
342-352, 510); `main.py` lifespan; Test `server/orchestrator/tests/test_tools_channel.py`.

**Interfaces:** `SidecarControlChannel.start()` begins a background attach loop that always
keeps one attach pending; a new stream from a peer that already has one replaces it (the old
one is closed); `invoke` uses the newest stream for the target peer.

- [ ] **Step 1: Failing tests**: `test_channel_attaches_before_first_invoke`;
  `test_newer_stream_replaces_older_for_same_peer`; `test_control_reattaches_after_sidecar_restart`;
  `test_caps_report_cached_on_connect`.
- [ ] **Steps 2-4**; CLAUDE.md Tools/Sync bullets updated for Tasks 9-14; sync.md 14 status.
- [ ] **Step 5: Commit** `fix(orchestrator): keep the phone control stream attached`.

**PR 3 done when:** gates green; open (`version:minor`), merge when green; controller
rebuilds and restarts the mini's sidecar first (`cargo build --release`, then restart its
agent), then restarts the mini's orchestrator and confirms the log now holds the 15 July rows.
The order matters: the orchestrator refuses a sidecar that does not echo `sotto/sync/1` on
`control.attach` (one error log, then no sync attaches until it restarts), so an orchestrator
updated ahead of its sidecar runs with phone sync off.

---

## PR 4: Phone (branch `feat/phone-tools` off main after PR 3 merges)

### Task 15: Timestamped toggles

**Files:** Modify `app/.../tools/ToolPolicyStore.kt` (~26-130),
`app/.../sync/SyncToolPolicyWriteThrough.kt` (~28-59); Test the matching test files.

**Interfaces:** `data class ToolToggle(val tool: String, val enabled: Boolean, val updatedAt:
Long, val confirm: String /* "always" | "never" | "default" */)`;
`ToolPolicyStore.toggles(): StateFlow<Map<String, ToolToggle>>`;
`suspend fun setEnabled(tool: String, enabled: Boolean)` stamps `now`;
`suspend fun applyRemote(toggle: ToolToggle)` (no write-through); `isEnabled` unchanged.
DataStore migration: each previously enabled id becomes `ToolToggle(enabled = true, updatedAt
= migrationTime, confirm = "default")`; nothing is recorded for other tools.
`SyncToolPolicyWriteThrough.write` carries `confirm` from the stored toggle.

- [ ] **Step 1: Failing tests**: `migrationStampsOnlyEnabledTools`, `setEnabledStampsNow`,
  `applyRemoteDoesNotWriteThrough`, `writeThroughCarriesConfirm`.
- [ ] **Steps 2-4** (`./gradlew test --tests '*ToolPolicyStore*'`), **Step 5: Commit** `feat(app): keep a timestamp and confirm with each tool toggle`.

### Task 16: Seed after the first drain; apply Mac edits

**Files:** Modify `app/.../sync/SyncEngine.kt`, `app/.../sync/SyncGraph.kt`; Create
`app/.../sync/ToolToggleSync.kt`; Test `ToolToggleSyncTest.kt`.

**Interfaces:** `class ToolToggleSync(store: ToolPolicyStore, mirror: SyncMirror, outbox:
SyncOutbox, deviceId: suspend () -> String)` with `suspend fun afterDrain()` (seed: write each
local toggle whose state or `updatedAt` differs from the mirror's `tool:global:<tool>` record,
with its own `updatedAt`) and `suspend fun onRemote(change: SyncChange)` (a winning
`tool_toggle` global record newer than the local toggle is applied via `applyRemote`).

- [ ] **Step 1: Failing tests**: `firstSyncIsUnion` (local on {sms}, mirror on {web_search,
  set_timer} -> after drain local on {sms, web_search, set_timer}, outbox holds sms only);
  `offlineToggleWinsAfterReconnect`; `olderRemoteDoesNotOverrideNewerLocal`;
  `remoteOffAppliesWhenNewer`.
- [ ] **Steps 2-4**, **Step 5: Commit** `feat(app): sync tool toggles both ways`.

### Task 17: Tools screen from the Mac's catalog

**Files:** Modify `app/.../ui/tools/ToolsScreen.kt` (~66-86) and its ViewModel; Create
`app/.../tools/ToolCatalogClient.kt` (`GET /v1/tools` over `SidecarDataPlane`) and a cached
copy in DataStore; Test `ToolsViewModelTest.kt`, `ToolCatalogClientTest.kt`.

**Interfaces:** `interface ToolCatalogClient { suspend fun catalog(): List<CatalogTool> }`,
`data class CatalogTool(val name: String, val displayName: String, val description: String,
val risk: Risk, val executor: String, val capability: String?)`. The screen groups by risk,
shows each tool's permission state, and requests the runtime permission when enabling.

- [ ] **Step 1: Failing tests**: `rendersEveryCatalogTool`, `fallsBackToCachedCatalogOffline`,
  `webSearchIsToggleable`, `enablingContactsToolRequestsReadContacts`.
- [ ] **Steps 2-4**, **Step 5: Commit** `feat(app): list every tool from the Mac's catalog`.

### Task 18: Contact names resolve on the phone

**Files:** Create `app/.../tools/ContactResolver.kt`; Modify `SmsToolExecutor.kt`,
`PlaceCallToolExecutor.kt`, `CapabilityProbe.kt`, `Capabilities.kt`, `AndroidManifest.xml`
(`READ_CONTACTS`); Modify `docs/specs/tools.md` (3.6 error codes, the `contacts` capability);
Test `ContactResolverTest.kt`, the two executor tests.

**Interfaces:** `sealed interface ContactResolution { data class Number(val e164: String, val
label: String) ; data class Ambiguous(val choices: List<String>) ; data object NotFound }`;
`class ContactResolver(source: ContactSource)` with `fun resolve(to: String):
ContactResolution`; `interface ContactSource { fun all(): List<ContactEntry> }` (Android impl
over `ContactsContract`). New tool error code `ambiguous` whose message lists the choices
(`"Mom (mobile)", "Mom (home)"`). Matching: phone-number-shaped input is normalized and used
as is; otherwise exact display name or nickname (case- and accent-insensitive), else a
unique prefix.

- [ ] **Step 1: Failing tests**: table test `resolvesRealWorldInputs` (the five shapes in
  Review Focus 5); `twoNumbersIsAmbiguousWithLabels`; `twoContactsIsAmbiguous`;
  `unknownNameIsNotFound`; `smsWithAmbiguousContactFailsWithChoices`;
  `smsResolvesBeforeConfirmationSoReadBackNamesTheContact`.
- [ ] **Steps 2-4**, **Step 5: Commit** `feat(app): resolve contact names for texts and calls`.

### Task 19: Confirm out loud, or with the card

**Files:** Create `app/.../voice/SpokenConfirmation.kt` (pure matcher + read-back),
`app/.../voice/VoiceConfirmationSession.kt`; Modify `ToolHandlerSeams.kt`
(`ConfirmationRequest` gains `arguments: Map<String, String>` and `readBack: String`),
`ToolConfirmationController.kt`, `rememberVoiceLoop` in `ui/conversation/VoiceModeScreen.kt`
(and `VoiceOverlay`), the conversation screen (host `ToolConfirmationCard`); Modify
`docs/specs/tools.md` 3.4 (spoken confirmation), CLAUDE.md voice bullet; Test
`SpokenConfirmationTest.kt`, `VoiceConfirmationSessionTest.kt`,
`ToolConfirmationControllerTest.kt`.

**Interfaces:**
- `enum class SpokenAnswer { YES, NO, UNCLEAR }`; `fun classify(transcript: String):
  SpokenAnswer` (yes words: yes, yeah, yep, send, send it, do it, go ahead, call, call them,
  sure, ok, okay; no words: no, nope, cancel, stop, don't, do not, never mind; a transcript
  containing both is UNCLEAR).
- `fun readBack(tool: String, args: Map<String, String>, contactLabel: String?): String`
  (`send_sms` -> "Text {label}: {body}. Send it?"; `place_call` -> "Call {label}?"; other
  high-risk tools -> "{summary}. Go ahead?").
- `class VoiceConfirmationSession(tts, dictation, earcon, clock)` with `suspend fun ask(request:
  ConfirmationRequest): Decision`: speak read-back, earcon, listen up to 8 s; UNCLEAR once ->
  "Sorry, send it or cancel?" and listen again; second UNCLEAR, silence, recognizer error,
  TTS error, or cancellation -> DENIED.
- `ToolConfirmationController` routes a request to the active voice session when one is
  registered (`registerVoice(session)` / `unregisterVoice()`), else publishes it for the card;
  the first decision wins and later ones are ignored.
- The voice loop reopens the mic after a reply that ends in "?" (both in-app voice mode and
  the wake overlay).

- [ ] **Step 1: Failing tests**: `classifyTable` (every word above, mixed case, trailing
  punctuation, "yes no" UNCLEAR); `readBackForSmsNamesContactAndBody`; `yesApproves`;
  `noDenies`; `silenceDenies`; `unclearTwiceDenies`; `unclearThenYesApproves`;
  `recognizerErrorDenies`; `overlayClosedMidQuestionDenies`; `cardUsedWhenNoVoiceSession`;
  `firstDecisionWins`; `replyEndingInQuestionReopensMic`.
- [ ] **Steps 2-4**; then the controller runs the on-device acceptance in the spec (timer,
  "text Mom", "no", silence) and records the result in the PR body.
- [ ] **Step 5: Commit** `feat(app): confirm high-risk tools out loud`.

**PR 4 done when:** gates green; open (`version:minor`), merge when green; controller installs
the APK and runs the acceptance.

---

## PR 5: SearXNG (branch `feat/searxng` off main after PR 1 merges)

### Task 20: SearXNG deployment and weather answers

**Files:** Create `deploy/searxng/compose.yml` (image `searxng/searxng:<pinned tag at least two
weeks old>`, `127.0.0.1:8888:8080`), `deploy/searxng/settings.yml`, `deploy/searxng/README.md`;
Modify `server/orchestrator/src/orchestrator/search.py`; `docs/specs/config-and-secrets.md`;
CLAUDE.md; Test `server/orchestrator/tests/test_search.py` with a recorded response fixture
`tests/fixtures/searxng_weather.json` and a test asserting `settings.yml` content.

**Interfaces:** `SearxngBackend.search` maps `answers` and `infoboxes` entries into leading
results (`title`, `url`, `snippet`), then the ordinary `results`, capped at `max_results`.
`settings.yml`: `search.formats: [html, json]`, `server.secret_key: "${SEARXNG_SECRET}"` (set
from an env file the README tells the operator to create, never committed),
`server.limiter: false`, `server.public_instance: false`, `outgoing.request_timeout: 3.0`,
`use_default_settings.engines.keep_only: [duckduckgo, brave, mojeek, wikipedia, open meteo]`.

- [ ] **Step 1: Failing tests**: `test_weather_answer_leads_results`,
  `test_results_capped_after_answers`, `test_settings_enable_json_and_only_listed_engines`,
  `test_compose_binds_loopback_only`.
- [ ] **Steps 2-4**, **Step 5: Commit** `feat: deploy SearXNG for web search and weather`.
- [ ] **Step 6 (controller, after merge):** start the stack on the mini, set
  `SOTTO_SEARXNG_URL=http://127.0.0.1:8888` in the orchestrator plist (bootout + bootstrap),
  verify `curl 'http://127.0.0.1:8888/search?q=weather+lisbon&format=json'` returns an answer,
  and ask the phone "what's the weather in Lisbon today".

---

## After PR 5 (controller)

File one issue each for the spec's follow-ups: Room mirror and durable outbox; compose-time
capability gate; project-scope enablement of phone tools; Android 14 foreground-service
budget for `ToolLoopService`; full write-through of projects, chats, messages and memories;
`app_control` and `set_location_mode` executors. Link them from CLAUDE.md where the gap is
described.
