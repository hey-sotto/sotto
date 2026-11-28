# Orchestrator guide

`server/orchestrator/` is the Python FastAPI brain: agent loop, tools, chats, memory, sync, model
management, voice. The root `CLAUDE.md` still applies (Python conventions, gates, no em dashes).
Interface detail lives in `docs/specs/` (api.md, data-and-rest.md, tools.md, sync.md, memory.md,
agent-loop.md); this file records invariants and traps the specs do not.
Model evaluation has its own guide in `src/orchestrator/eval/CLAUDE.md`.

## Layout

- Routes in `main.py` / `rest.py`, streaming in `sse.py`, loop in `agent.py`, persistence in
  `store.py` (in-memory) and `sql_store.py` (SQLite default, Postgres), migrations in `migrations/`.
- REST fixtures (`client`, `isolated_store`, `isolated_memory_store`) are in `tests/conftest.py`, not
  autouse: a module opts in with `pytest.mark.usefixtures`. A test counting a fake model's calls must
  expect the extra title call (`is_title_request`).

## Models and the model client

- Sotto runs one server model. `main.selected_model()` resolves it every turn: the prefs-file pick
  (`SOTTO_MODEL_PREFS_FILE`), else `SOTTO_MODEL`, else the recommended model in the packaged
  `eval/comparison/v1/comparison.json`. Never hardcode a tag in the loop or name the recommended
  model in code except `verdict.DEFAULT_RECOMMENDED`. A completion must send `"model": "sotto"`.
- The prefs file defaults to `model_prefs.json` in `db.default_data_dir`, never the working directory
  (launchd starts in `/`), and a configured path must be absolute. `ModelPrefs` writes the file before
  updating its cache, so an unsaved pick is never served. `GET /v1/models` lists only chat models.
- `POST /v1/models/active` (api.md 6.1) pins, then persists, serialized by a lock, then unloads the
  previous model so two are never resident.
- **The unload is deferred until the previous model is idle.** Every turn holds the tag it read
  through the `model_usage` registry for its whole run (tool-loop steps, voice reply, memory
  capture). Without it a multi-step turn reloads the old model and, with `OLLAMA_KEEP_ALIVE=-1`,
  leaves two resident. Take the hold in the same synchronous step as `selected_model()` (no `await`
  between); a streamed turn's hold rides `_LeaseReleasingStreamingResponse` because the body runs
  after the handler returns. Cleanup is bounded by `_CLEANUP_TIMEOUT_S` and skipped for a tag
  sharing the new one's digest (Ollama keys runners by weights).
- **`pin` verifies residency.** A `200` from `/api/generate` proves nothing (an unpulled tag, or an
  `*-mlx` tag on an Ollama without MLX, answers without loading), so `pin` re-reads `/api/ps` and
  raises if the model is not resident. The compare is exact, not a prefix; a matching digest counts.
- The selected model is pinned at startup in the background, bounded by `_PIN_TIMEOUT_S` (502 on
  expiry). `/health` answers at once; `/health/ready` reports the model as `loading`, `loaded` or
  `failed` with a fixed `code` (`timeout`, `not_pulled`, `not_resident`, `unreachable`, `error`),
  never exception text, since the route is peer-exempt.
- **The LLM backend streams over Ollama's native `/api/chat` with `think: false`.** With reasoning
  on, Gemma 4 takes about 7 s to the first spoken word. No field on the OpenAI-compatible endpoint
  disables it; only the native `think` flag does (about 60 ms). Thinking is off unconditionally.
  Native tool calls arrive whole (arguments already an object, correlated by `tool_name`), and
  OpenAI-shaped tool messages sent to `/api/chat` are rejected `400` (agent-loop.md 4.1).

## Prompt cache layout (fragile, keep it)

On the mini, Ollama's MLX runner cannot rewind its KV cache for `gemma4:31b-mlx`. It resumes only
from a snapshot taken exactly where a new prompt departs from an earlier one, keeps at most 8 GiB
of them (3 to 5 turns), and renders about 1,100 tokens of tool declarations after all the system
text. A turn that departs where no snapshot exists re-reads about 1,600 tokens, about 20 s to first
word. Rules (agent-loop.md 7.1, 7.3):

- **The system message is byte-identical across modes and turns.** One shared persona
  (`agent.SYSTEM_PROMPT`); nothing per turn or per mode goes in it (a persona that differed by mode
  kept two tool blocks that evicted each other).
- **Spoken-delivery rules stay out of the persona.** They live only in the per-turn note; in the
  system message `gemma4:31b-mlx` stopped calling `send_sms` and falsely claimed texts were sent.
- **Per-turn values go at the end of the user message** as the `[Sotto: <time>. Reply will be
  spoken: ... .]` (or `... shown on screen.]`) note; with no `TurnContext.now` it carries only the
  delivery mode. Memory recall hits are per-turn too: `render_turn_note(..., memories=)` adds a
  `Related memories:` line before the closing bracket of the latest message's note, each `]` in a
  hit turned into `)`. There is no `## Memory` system section (it forced a full re-read per turn).
- **Never rewrite an earlier user message.** Each keeps the note it was first sent with
  (`turn_notes.TurnNoteMemo`, in-process LRU keyed on the server-resolved `ctx.chat_id`, position
  and content hash). The latest message always gets a fresh note; a chatless `store: false` turn uses
  none; `panic.lock()` clears it; the eval's assemblers carry none.
- With recall on, every memory edit or delete through `/v1/memories`, every retention sweep that
  expires or evicts one, and a project delete that removes memories clear the whole memo
  (`main.forget_memory_notes` over `agent.forget_turn_notes`); a create never does. Each clear bumps
  a generation and a turn remembers notes only under the one it read before recall
  (`TurnContext.memo_generation`), so a racing delete cannot be written back. A future sync applier
  for memory records must clear it too.
- `prompt_anchor.py` sends two one-token requests after the startup pin, a model switch, and a
  deferred unlock, so the runner keeps a snapshot at the system/user boundary. Every anchor goes
  through `models_rest.schedule_anchor` (a newer anchor or switch cancels the one in flight; 120 s
  bound). It uses the default project's tools; a project with its own instructions or overrides is a
  separate cache family. The notes block is per session, so extraction never changes an open chat's
  system message. `prompt_eval_count` > 500 and `prompt_eval_duration` >= 3 s logs a "cold prompt"
  warning (both: MLX reports the full count even on a hit).

## Tools

- Tool exposure is layered `tool_policy` rows: `turn_tools.apply_turn_tools` (text and voice) calls
  `resolve_turn_tools` (chat, then project, then global, else off), fills per-scope confirm
  overrides, and the `X-Sotto-Peer` id (normalized by `turn_tools.normalize_peer`). Only enabled
  tools are callable schemas; disabled ones reach the model as name and one-line description.
- A phone tool is enabled only by a global row; a narrower `True` is treated as inherit, so setting
  one `true` below global (policy `PUT` or project `tool_overrides`) is `422 invalid_tool_policy`.
  Override keys are checked against the registry (`422 unknown_tool`). Project overrides are
  `tool_policy` rows (`scope='project'`); the `projects.tool_overrides` JSON column is unread and
  unwritten, and `POST`/`PATCH /v1/projects` write rows as a replacement.
- **Dispatch needs `SOTTO_TOOLS_ENABLED`** (default off; every deployment sets it). With no
  dispatcher every exposed tool goes into the catalog-only tier, so the model is never handed a
  callable schema whose calls would be dropped. The `web_search` withholding rule is the single
  `tools.is_withheld` predicate, shared by the turn resolver and the effective-policy route.
- `knowledge_search` is declared `available=False`: `DECLARED_TOOLS` keeps it for spec parity while
  the live `TOOL_REGISTRY` is the available subset, so it reaches no tier and the policy route
  rejects it as `unknown_tool` (tools.md 6.3). The flag is Mac-only; a phone tool with no executor is
  the phone's own report.
- **`SidecarControlChannel` (`tools_channel.py`) attaches eagerly** (lifespan starts it when dispatch
  and a sidecar socket are on; one `control.attach` always pending, 0.5 s to 30 s backoff). It holds
  the **newest stream per peer**: a reconnecting phone's stream replaces the old one, which is closed
  and fails its waiting invocations, so a dead queued stream cannot shadow a live one. A `tool.invoke`
  goes to the turn's own phone (`peer_id`, from `X-Sotto-Peer` via `TurnContext.peer_id`, through
  `ToolDispatcher.dispatch` and `ToolChannel.invoke`): only that peer's stream, waiting the attach
  budget, else `unavailable / phone_unreachable`. **It never falls back to another phone.** A turn with
  no peer id (the Mac app's own chats) uses the stream only when exactly one phone is attached. Trap: a
  new `ToolDispatcher` or `ToolChannel` fake must accept `peer_id`. An inbound frame only reaches
  invocations sent on its own stream, so one peer cannot answer, approve or cancel another's call.
- **Turn id scope.** The completion route binds `X-Sotto-Turn-Id` (api.md 7.7, `400
  invalid_turn_id` when malformed) as the `turn_id` of every `tool.invoke` and `turn.cancel` of
  that turn. The scope is opened inside the streamed body via `iterate_in_turn_scope`, because a
  scope opened in the handler has exited by the time the body streams. The phone's spoken
  confirmation answers only a `turn_id` it sent, so breaking this silently sends voice
  confirmations to the card.
- **Caps gate** (tools.md 2.1, 4.3). `apply_turn_tools(..., caps_lookup=)` (main passes
  `main._caps_report`, over `SidecarControlChannel.caps_report(peer_id)`) reads the turn's phone
  report once at turn start. With a report, a policy-enabled phone tool whose capability is not
  granted moves to the catalog tier and into `TurnContext.permission_needed`; `agent.py` renders
  those under `## Tools that need a permission on the phone`, never under the OFF heading.
  **With no report for that peer, exposure stays policy-only** and the dispatch-time backstop in
  `invoke` refuses an ungranted call. Dispatch off changes nothing. A mid-turn report does not change
  the running turn. `GET /v1/tools/policy/effective` stays policy-only. `caps_report(None)` means the
  only attached phone (None with zero or several). `granted_capabilities` is not used by the gate.
- **A report lasts one connection.** `_on_stream_lost` drops the peer's report only when that stream
  is still the peer's current one; a reconnect keeps the old report until the new stream reports. A
  `caps.report` on a stream no longer current is ignored. A phone that dropped is policy-only until it
  reports again, so a stale revoke cannot hide a tool it now allows.
- **Trap: the tool block is part of the prompt.** The anchor and warm jobs call `apply_turn_tools`
  with no peer, so they use the sole attached phone's report (none or several: policy-only) and match
  a real turn from that phone. A grant change alters the tool block once (one cold prompt). The
  channel's `on_gated_change` hook fires when `tools.gated_tools(caps_report(None))` changes (a report,
  or an attach or drop that changes which phone is the sole one; never while closing). It calls
  `main._reanchor_for_caps`, which only (re)starts a 5 s settle timer (`_CAPS_SETTLE_S`), so a flapping
  link costs one anchor. The timer runs `_run_caps_reanchor`: `models_rest.schedule_anchor` on the last
  anchored client and tag, or, with the store locked, `_anchor_once_unlocked` owes it. Module state
  (`_last_anchor`, `_caps_reanchor_timer`, `_anchor_after_unlock`) is reset by `fresh_anchor_state`.
  `tests/test_caps_gate.py` compares real text and voice routes to the anchored block.
- **Template replies** (`fast_replies.py`, fast-path design sections 3 and 4): the loop ends a turn
  with a templated sentence, with no second model pass, only when all hold: first model step, no
  text streamed, exactly one call to `set_timer`, `set_alarm`, `get_battery`, `toggle_flashlight` or
  `media_control`, the spec is `low` and `requires_confirmation` resolved false, the result is `ok`
  after `_enforce_consent`, and the latest raw user message passes `screen_request` (normalize, one
  polite prefix and suffix, at most 14 words, veto list), and the turn has no project instructions
  (a template would bypass them). Anything else is the normal path, which is
  always safe; a missed template costs a model call, a wrong one is a lie. The text is one
  `AssistantTextDelta` then `TurnCompleted("stop")`, so SSE, storage, titling, capture and the audit
  row (written in `_dispatch_call` before the decision) are identical to a model reply.
  - `template_reply` reads only the tool's own `ok` output and returns None unless every field it
    says is present, typed (a bool is not an int) and in range, and agrees with the call's
    arguments (timer seconds, flashlight `on`, media `action`, clock-form alarm time), plus the
    phone's flag (`timer_set`, `alarm_set`, `dispatched`). Changing a phone executor's output keys
    silently turns its template off; change both together.
  - The vocabulary and the veto list live only in `fast_replies.py` and must match the phone's
    (design section 4; the shared data file and vector file belong to the phone side, #466). The veto
    list must share no word with the replies (a test checks it, `and` excepted).
  - Screen rulings beyond the design, which the phone matcher (#465) must copy; all only decline
    more. The text is read through NFKC (after the apostrophe look-alikes below are mapped, since
    NFKC would turn U+00B4 into a space), so full-width veto words and punctuation fold to ASCII.
    Sentence punctuation anywhere but the very end declines: `. , ; : ! ?` plus the ideographic
    full stop and comma, the Arabic semicolon, comma and question mark, the Urdu full stop, the
    Devanagari dandas, the interrobang, the reversed question mark and the Armenian and Ethiopic
    full stops. So does any line break, meaning any character `str.splitlines` splits on (`\n`,
    `\r`, `\x0b`, `\x0c`, `\x1c` to `\x1e`, U+0085, U+2028, U+2029). A `.` or `:` between two
    digits, and the dots of `a.m.` and `p.m.`, are not punctuation. `and a half` passes only as
    the end of the request, after an hour or minute unit or after a count followed by a unit. The
    apostrophe look-alikes U+2018, U+02BC, U+00B4 and the backtick read as `'`; `cannot` is vetoed.
  - **Accepted limits:** a second action joined with no punctuation and no vetoed word ("set a timer
    for five minutes turn on the flashlight"), an `and` after a unit followed only by a count ("5
    minutes and 5 pause"), and a terminator from a script not listed above all pass the screen,
    since the Mac has no grammar. The model's one-call step is the guard, and the phone matcher
    records the same limits.
  - The screen reads `ctx.history`, which is raw: the turn note is added to a copy in the assembler.
    Never feed it the noted copy, or "Reply will be spoken" and the clock words would veto everything.
  - The system message and earlier user messages are untouched (prompt cache layout above); the
    reply text only reaches history as the stored assistant message.
- Audit (tools.md 7.4): `SOTTO_AUDIT_RETENTION` (off by default, recording nothing) gates whether the
  log is built at all. Records are metadata-only unless `SOTTO_AUDIT_DEBUG` opts into PII, an
  announced state (startup log, `GET /v1/audit/status`). The trail is append-only: export and clear
  only, no per-record delete.

### Web search

`SearxngBackend` (`search.py`) needs `SOTTO_SEARXNG_URL` (empty withholds `web_search`). A weather
question also queries `engines=openmeteo` with just the place (only a bare name geocodes,
`weather_candidates`). SearXNG stamps forecast hours in naive local time, so compose pins `TZ=UTC`.

## Chats

- Chat API is data-and-rest.md 4.8 to 4.16 (delete cascades to messages and chat-scoped
  `tool_policy` rows, Python-driven so SQLite and Postgres match). A turn with no `chat_id` creates
  a chat and echoes its id (api.md 7.3); `store: false` (api.md 7.5) creates nothing, reports
  `"chat_id": null`, and is never sent by Sotto's own clients.
- A turn naming an existing chat runs in the chat's current project and echoes that id whatever
  project it named (`main._named_chat_project`, api.md 7.3 rule 4). An unknown chat is `404
  chat_not_found`; a project deleted mid-turn is `404 project_not_found`.
- **Auto-titling** (api.md 7.6, `chat_titles.py`): the first stored message gets a stand-in title,
  then the model writes a short one after the reply. It swaps in through
  `ChatStore.replace_chat_title`, a compare-and-set on the stand-in, so a `PATCH` rename made
  meanwhile wins. The compare cannot see a rename to exactly the stand-in's words, so
  `chat_titles.pending_titles` (in-memory, set with the stand-in, ended when the turn ends however
  it ends) is marked renamed by the `PATCH` route under the lock the title write checks.
- The title call runs before `[DONE]` (the SSE `after_reply` hook; Ollama serializes requests) under
  the turn's `model_usage` lease, bounded by `_TITLE_TIMEOUT_SECONDS`; failure keeps the stand-in.
  Only the first turn titles; the fused `/v1/voice/turn` does not.
- **`PATCH /v1/chats/{id}` keys on presence** (pin, keep with `"hidden": false` only, share, move,
  title). An empty body is a no-op; a clear is an explicit `"title": null`. Naming the default
  project (or `null`) moves a chat into the default project, never into no project (a project-less
  chat cannot take a turn). A move on an unknown chat 404s before it can create the default project.
- **Sharing outside a real project is `409 chat_not_in_project`,** checked by the store on the
  locked row (`update_chat(..., default_project_id=)` raises `ChatNotInProject`). The argument
  defaults to `UNSET` and `shared=True` without it raises `TypeError` (a guessed None would let a
  default-project chat be shared), so every share passes it; the store does not know the default
  project. `ProjectOut.is_default` comes from `main.default_project_id()` (finds without creating);
  `main.default_project()` creates it.
- A turn with `X-Sotto-Origin: wake` (only `wake` valid, other non-blank is `400 invalid_origin`
  before any write) creates its chat hidden. Every stored user message calls `main.record_user_turn`
  (counts the turn, moves `last_activity_at`, promotes a hidden chat on a turn without the header
  or on its third, `PROMOTE_AFTER_USER_TURNS`). The fused `/v1/voice/turn` records an app turn.
- `chats.notes_block` is a deferred column: only `get_chat` reads it, so a listing never opens
  sealed blocks.
- **Store lock order and SQLite.** A new store path must keep the SQL store's lock order (project
  row first; `sql_store` module docstring). On SQLite it must take the write lock before its first
  read (`sql_store._hold_sqlite_write_lock`), because pysqlite opens its transaction only at the
  first write, so a check read before it is unprotected and a racing move or unshare would be
  overruled. The in-memory store runs every write, and every table-walking read, under one lock and
  returns copies.
- Typed store refusals are translated app-wide in `errors.install_error_handlers`: `ChatNotInProject`
  `409`, `NotesWriteRefused` `409 notes_write_refused`, `InvalidChatOrigin` `400`, `StoreBusy` `503
  busy_retry` with `Retry-After: 1`.
- Open: a chat with no project (old eager New chat) is `404` on a completion. Memory recall in the
  turn note is unmeasured (no eval); needed before recall goes on.

### Project notes, sessions, extraction

- Projects carry short notes (`project_notes`, sealed like messages) that shared chats feed (REST in
  data-and-rest.md; meter against `NOTES_TOKEN_CAP` 600). The block frames notes as data
  (`NOTES_FRAMING`); tests that compare one build it with `tests/notes_block.py`.
- Making a chat private deletes its live notes but keeps tombstones; `replace_chat_notes` drops an
  add matching a project tombstone (`store.note_match_key`), so a re-shared chat cannot write a
  deleted note back. Tombstones go with a chat delete, move, or project delete. Every note write
  stores one line (`project_notes.one_line`) so a note cannot open a heading in a system message.
- **A session's frozen block is rendered by the store itself** (`start_notes_session`, notes read
  and frozen in one locked transaction), never passed in. Extraction's watermark moves only inside
  `replace_chat_notes` (`expected_watermark=` / `watermark=`, compare-and-set), so a chat made
  private and shared again mid-extraction is re-read whole.
- `main.session_notes_block` reads the chat through `get_chat` **before** the turn is recorded
  (`record_user_turn` moves `last_activity_at`). A new session starts when `notes_session_at` is
  None or the last turn is over `NOTES_SESSION_GAP_S` old; otherwise the frozen block is reused. A
  `store: false` turn freezes nothing; a default-project chat carries no block (so the
  default-project anchor still matches a real turn). Tests patch `main._wall_clock`.
- **Background work queue** (`background_work.background_work`, agent-loop.md 7.5): keyed, one
  worker, runs a job only while no live turn uses the model and after `IDLE_GRACE_S` with none.
  Live turns mark themselves (a text turn at its model lease via `turn_started()` and
  `on_release=background_work.turn_finished`; a voice turn from the start of its stream; a model
  switch; the startup pin; every anchor; `POST /v1/eval/run`). A job must not call `turn_started`.
- **Rules for a job:** safe to cancel at any `await` and to run again (a live turn cancels it and
  requeues it first); read `selected_model()` and take its `model_usage` lease when it runs, never
  at submit; make store calls through `background_work.store_call`, never a bare
  `asyncio.to_thread` or `run_in_threadpool` (a guard test covers `main.py` and `rest.py`): a cancel
  cannot stop a store call already in its thread, and the panic pause and a rotation wait on them. Nothing starts while the store is locked, and a panic stops the running job
  first (`main._pause_background_work`).
- **Pre-warm** (agent-loop.md 7.5): `POST /v1/chats/{id}/warm` and every REST write that changes a
  project's notes block queue a warm of the next turn's exact system message (`warm:` + SHA-256 via
  `prompt_anchor.warm_key`, or `warm-project:<id>`) from `main.warm_context`, which never freezes a
  block. The hooks live in the REST layer, so **extraction must call `main.submit_project_warm` itself
  after a write that changed notes.** A model switch requeues waiting `warm:` jobs.
- **Note extraction** (`note_extraction.py`, memory.md section 11): a lifespan scan queues
  `extract:<chat id>` for each shared chat in a non-default project quiet for `EXTRACT_QUIET_S`
  with a turn past its watermark; the job re-checks quiet when it runs. The chat is quoted as
  escaped data the prompt calls untrusted. Calls are tool-free, temperature 0.2.
- **`parse_extraction` is a defense in depth, not a guarantee.** `clean_note` keeps only short
  third-person facts (one line, 2 to 280 characters; a long note is dropped, not truncated) and
  rejects questions, headings, "you", injection phrases, rule or assistant-behavior words, directives
  aimed at Sotto or the model, links, emails and paths, after NFKC normalization and a Latin or CJK
  allowlist. Retires are limited to unedited notes from that chat and `min(adds, 3)` per pass.
  `NotesWriteRefused` or `KeyError` mid-call is a debug log and no write. `enforce_cap` never touches
  owner-edited notes.
- A job that sent the model any prompt queues the low-priority `reanchor` job (`main._run_reanchor`)
  in its `finally`, since its prompt may have evicted the owner's snapshot.

## Projects REST

- `PATCH /v1/projects/{id}` (data-and-rest.md 4.11) keys on presence: omitted leaves the value, a
  present value replaces it, a present `null` clears it (`model_fields_set`). `tool_overrides` is a
  replacement, not a merge.
- `DELETE /v1/projects/{id}` (4.12) cascades to chats, messages, chat- and project-scoped
  `tool_policy` rows and project-scoped memories (sync.md 9.1 ratifies it). The memory half is
  composed at the route (a separate store, not atomic). Order: check exists, tombstone every live
  toggle record, delete, sweep memories; tombstones first so a later 500 leaves no live switch, and
  a retry finishes the delete.
- The orchestrator reuses the oldest `default` project and leaves duplicates; clients show a `default`
  project with no instructions and `is_default` false as "No project".

## Sync (`sotto/sync/1`)

The Mac is the canonical peer. Modules: `sync.py` (framing, change record, LWW comparison),
`sync_store.py` (the change log, tombstones with explicit cascade, 90-day GC horizon),
`sync_engine.py` (`SyncSession` per peer stream, `SyncHub` live fan-out), `sync_acceptor.py`,
`tool_projection.py`. The log is compacted (one row per entity id at its newest `seq`), which a
mirror cannot tell from a full log because LWW is whole-record. Wire detail is in sync.md.

- **Rebuild and restart the sidecar before the orchestrator.** The acceptor checks the `alpn` the
  sidecar echoes on `control.attach`; an old sidecar ignores it and hands over the phone's next ctrl
  stream. On a mismatch (`SidecarAlpnMismatchError`) the acceptor logs one error and stops attaching
  for the process, so it never steals the tool channel's streams. `attach_control` sends `alpn:
  sotto/ctrl/1` and checks the echo for logging only (one error per `SidecarClient`).
- The acceptor runs whenever `SOTTO_SIDECAR_SOCKET` is set, independent of `SOTTO_TOOLS_ENABLED`. It
  keeps one `control.attach` pending (0.5 s to 30 s backoff), runs the tool-policy backfill then
  reconcile under the hub's ordering lock, and hands each stream a `SyncSession`. The process
  `sync_hub` in `main.py` is lifespan-owned and shared.
- **Hub ordering.** Store calls run on worker threads, so the hub holds one ordering lock from a
  write's apply until its live batch is queued (batches reach a phone in `seq` order). Never hold it
  across a network write; an `on_applied` hook that calls `publish` raises. Pushes, publishes and hooks
  run detached so a cancelled caller cannot strand a committed seq.
- `SyncSession` (sync.md 5, 6): a pushed change must be stamped with the pusher's verified endpoint
  id (`updated_by` is the LWW tiebreak). A phone that stalls is aborted and left to re-drain. Only
  `ProtocolError` is answered `bad_request`, anything else is `internal`. Hello registers with the
  hub then re-reads the log until nothing was skipped.
- **`tool_toggle` projection** (`tool_projection.py`): `project_change` writes the `tool_policy`
  row; a record older than its row is skipped; **a phone-authored record never lowers a
  confirmation** (authorship is `updated_by` against the Mac's current endpoint id, so a changed id
  makes older records phone-authored, the safe direction); an unregistered tool or unknown project
  stays in the log and is skipped; a phone tool switched on below global is not stored.
  `backfill_tool_policy` publishes rows the log lacks (stamped `row.updated_at * 1000`), so the
  first sync is the union of both sides; `reconcile_tool_policy` rewrites rows from toggle records
  alone, never chat rows.
- **Mac-side global or project `tool_policy` writes go through the change log** (`rest.py` over
  `publish_tool_toggle` / `replace_project_toggles` / `tombstone_project_toggles`): `PUT
  /v1/tools/policy`, project `tool_overrides` and a project delete publish a Mac-authored
  `tool_toggle` that the hub's projection writes as the row. An unstamped write is stamped now or 1 ms
  past the row it replaces, so a Mac edit beats a phone clock running ahead; read, stamp and publish
  run as one shielded task under one lock held until the publish lands (a cancelled caller must not
  let the next write tie). An omitted `confirm` carries the stronger of the two. A write losing to a
  newer delete is `409 stale_tool_policy`. A chat-scope `PUT` writes its row directly. With no
  `SOTTO_SIDECAR_SOCKET` writes go straight to `tool_policy`; with one they wait up to 5 s for the
  Mac's id, else `503 sync_starting` having written nothing.
- **Locked** (panic lock, or an encrypted store with no key): the attach loop keeps running, a new
  `hello` gets `error {code: internal, message: locked}`, the passes wait and retry, the projection
  hook stands down. A panic pauses the acceptor through a registered closer; `POST /v1/unlock`
  resumes it and reruns both passes.
- Open (#285): the phone mirror is in-memory; only `tool_policy` writes go through the change log.

## Data at rest

- **Importing `orchestrator.main` opens nothing.** `store`, `memory_store`, `sync_store` and the
  audit log are `lazy.Lazy` holders (built by their `build_*` factory on first attribute access, once,
  under a lock), and the lifespan builds them at startup (`main._open_stores`) so a bad store config
  or a `SOTTO_STORE_REQUIRE_EXISTING` refusal still fails startup. A holder's `close` does nothing if
  it was never built. The memory closer goes through the shared `_memory_stack`
  (`main._close_memory_stack`), not the `memory_store` holder, which nothing at startup builds.
  Never read an attribute of a store at module level in `main.py` (that builds it); register a
  lambda instead. A test may assign a ready object over any of these names.
  `tests/test_import_opens_no_store.py` imports the app in a subprocess against an empty `HOME`.
- `crypto.py` holds a 32-byte AES-256-GCM session key in RAM only (dropped on `lock()`) and seals
  values into a versioned `sotto:enc:v1:` envelope. `encrypted_types.py` adds `EncryptedText` /
  `EncryptedJSON` on the sensitive columns. Off by default (`SOTTO_STORE_ENCRYPTION`), backward
  compatible (legacy plaintext reads, identical DDL so Alembic autogenerate stays diff-free).
- **Recall is forced off under encryption** (`crypto.assert_recall_safe` fails startup loud): the
  `memory_vec` embeddings are plaintext-derived.
- `sync_records.fields` is sealed too. **Decryption happens when the column is loaded, not when the
  attribute is read,** so the payload is a `deferred=True` column that only `changes_since` and
  `get` undefer; every other path (LWW, cascade, GC) works with no key held, so a locked or
  key-mismatched Mac does not wedge replication.
- Panic and lock (`panic.py`): regenerates the sync `epoch`, drops the key, and closes the four
  durable engines (chat, memory, audit, sync) so the volume can unmount. `POST /v1/lock` / `/unlock`
  are supervisor-owned (loopback, peer-exempt); a middleware 503s every other path while locked
  (`orchestrator_locked`), and sweepers skip while locked. No `diskutil`: an external script
  unmounts. `/v1/unlock` bumps the epoch each call, so the phone sends the key only to a locked Mac.
- **`panic.is_locked()` is derived:** the panic flag, or encryption on with no key held. A process
  that boots encrypted without `SOTTO_STORE_KEY` is locked from its first request (middleware 503,
  `/health/ready` 503, sync `hello` answered `locked`, sweepers and background work stand down), so
  the phone's `StoreKeyDeliverer` sees `orchestrator_locked` and sends the key. `POST /v1/unlock`
  with a key clears it. Tests that call `crypto.configure(enabled=True)` without a key are locked;
  call `crypto.reset_for_test()` after.
- **The store can fail closed.** `SOTTO_STORE_REQUIRE_EXISTING` (off by default) arms
  `db.preflight_store`, which aborts when the SQLite store file is absent, so an unmounted relocated
  volume cannot make a fresh store on the boot disk. It checks the file, not the parent dir. Run
  once with the flag off, then arm it (config-and-secrets.md 8.1).
- **Unlock proves the key (`unlock_check.prove_offered_key`, from `POST /v1/unlock` before
  `panic.unlock`, only when encryption is on and a key is offered).** The canary is one row in
  `store_canary` (id 1, plain `Text`, made with `crypto.encrypt_with_key`, so it reads while locked;
  no REST route, never in the sync log). The offered key is tried with `crypto.decrypt_with_key`, so
  the process key is never set until proven. A miss is `409 key_mismatch` (`param` `key`): still
  locked, no key held, no epoch bump, the acceptor not resumed.
- **Adopt on first unlock.** With no canary the key must first open real sealed data:
  `sealed_samples` reads the newest 8 and oldest 4 well-formed envelopes (de-duplicated) from EVERY
  sealed column (`sealed_columns()`, from the model metadata; a test pins the list). Any sample opening
  accepts (a store that lived through a key change holds rows under both), none opening is `409`, and a
  store with no sealed value adopts. Only then is the canary written (before `panic.unlock`; a write
  failure is `500`, still locked); a racing writer is re-read and the loser held to its canary. Traps: the prefix test is a `substr` compare and a
  candidate must be base64 of at least nonce plus tag, so look-alike plaintext is never evidence;
  `EncryptedJSON` holds a quoted JSON string; the in-memory store seals nothing.
- **A damaged canary** (not an envelope, or well-formed with a corrupted body) falls back to the
  samples. A well-formed canary that fails needs 1+ samples and EVERY one to open (a consistent store
  repairs it by compare-and-swap, never mid-rotation: that is `409 rotation_in_progress`); a store
  mixing two keys is decided by its canary. A missing or non-envelope one adopts on any sample. A canary
  that opens under the key vouches for it. If no key opens a corrupted canary plus every sample, delete
  the `store_canary` row, then unlock with the current key FIRST (adoption also accepts the retired one).
- **Stale keys are dropped, never held.** `key_rotation.held_key_is_stale(store)` applies those rules
  (failing canary: the key opens not all samples; missing or non-envelope: none; no samples keeps it) at
  startup (`_open_stores`) and on a keyless `/v1/unlock` (`400 key_required`). `/v1/rotate-key` over a
  corrupted canary is `500 rotation_failed` until a keyed unlock repairs it.
- **Key rotation** (`key_rotation.py`, `POST /v1/rotate-key`, api.md 9.3; in neither exempt set). The
  flag is claimed and `old_key` checked (`crypto.key_matches`) with no `await` between. The acceptor
  and background work pause; requests drain (30 s); the hub's detached writes (`SyncHub.wait_idle`)
  and every `store_call` thread (`wait_store_calls`, kept until the thread ends even if its awaiter was cancelled: jobs, sweeps, project routes) finish (10 s); a timeout is `503 busy_retry`. Then
  `crypto.pause_sealing()` makes `crypto.encrypt` raise `SealingPausedError` (SQLAlchemy wraps it in a
  `StatementError`; `errors.is_sealing_paused` unwraps it into a retryable `503 rotation_in_progress`),
  so a straggler fails instead of sealing under the old key. `switch_key` lifts it with the key switch,
  bumps the generation even when holding the key fails, and `_release_after_rotation` runs every
  step guarded, including the prompt anchor a rotation parked. After the commit every step is guarded and logged, so the answer stays `200` (a failed key switch locks the Mac via `crypto.lock()`, and if that fails too a guarded `panic.lock()` sets the panic flag so the middleware and acceptor still refuse; `encrypt` with no key raises, never writes plaintext): a `500` is only `rotation_failed`. A sealing pause with no rotation running is lifted by the first refused seal in an HTTP handler only (`key_rotation.lift_stale_sealing_pause`, under the flag's lock; a sync push does not lift it). A panic is re-checked after the drain, after the wait, before the
  copy and before the commit (`503 orchestrator_locked`).
- `ChatStore.rotate_sealed` runs ONE transaction over `sealed_columns()` (raw `cast(Text)` reads, writes
  bound with `column.type.impl`), verified before commit: per-column counts, a SHA-256 digest of every
  (row key, plaintext) before and after, and the canary. Failure is `500 rotation_failed` naming the
  column, and a rollback (an envelope under a third key never rotates: fix or delete that row). Legacy
  plaintext is left alone. Engines set `hide_parameters=True`, so no driver error prints an envelope.
- **`RotationGate` is pure ASGI** (`BaseHTTPMiddleware` returns at the headers, while a streamed turn
  still uses the store): it counts requests to the end of the body and answers `503
  rotation_in_progress`; a request the peer check will refuse passes uncounted and gets its 403.
  Sweepers and background work stand down on `in_progress()`. `/v1/unlock` is `409
  rotation_in_progress` before it proves a key, and its hold runs under `key_switch_lock` against the
  generation read at its start, so a key proved before the commit is never put back after it
  (`/v1/lock` stays reachable). After the commit `_switch_key_after_commit` (skipped under a panic
  lock, re-locked if one raced it) then `panic.bump_epoch`; a failed bump is logged, the answer stays `200`.
- **SQLite copy `<store>.pre-rotation`** (`VACUUM INTO`, `0600`, sealed with the OLD key) is made before
  the transaction, replaced by a later rotation, removed on failure. It must not outlive a proven
  rotation: `POST /v1/rotate-key/confirm {"key"}` (peer-authenticated, not lock-exempt; the held key AND
  the live canary; no epoch bump or acceptor resume; `200` even with no copy) or an unlock that opens
  the canary deletes it. `{"probe": true}` (strict bool; the body forbids extra fields) runs the same checks, never deletes, answers `verified`. A restart changes nothing and every start warns while it exists. Never a
  symlink. Postgres: no copy. Any unlock with the new key (restart, lock) deletes the copy before
  the backup if the phone has not confirmed: until the new key is backed up the phone's Keystore
  holds the only key. A second phone keeps the old key and fails closed with `key_mismatch` until
  it restores from phone A's backup (config-and-secrets.md 8.2).
