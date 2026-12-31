# Orchestrator guide

`server/orchestrator/` is the Python FastAPI brain: agent loop, tools, chats, memory, sync, model management, voice. The root `CLAUDE.md`
still applies. Interface detail lives in `docs/specs/`; this file records invariants and traps the specs do not. Model evaluation: `src/orchestrator/eval/CLAUDE.md`.

## Layout

- REST fixtures (`client`, `isolated_store`, `isolated_memory_store`) are in `tests/conftest.py`, not autouse;
  a test counting model calls must expect the title call. Frozen build (`packaging/orchestrator.spec`): new data files need a spec line.

## Models and the model client

- sotto runs one server model. `main.selected_model()` resolves it every turn: the prefs-file pick
  (`SOTTO_MODEL_PREFS_FILE`), else `SOTTO_MODEL`, else the recommended model in the packaged
  `eval/comparison/v1/comparison.json`. Never hardcode a tag in the loop or name the recommended
  model in code except `verdict.DEFAULT_RECOMMENDED`. A completion must send `"model": "sotto"`.
- The prefs file defaults to `model_prefs.json` in `db.default_data_dir` (launchd starts in `/`); a
  configured path must be absolute. `ModelPrefs` writes the file before its cache. `GET /v1/models` lists chat models only.
- `POST /v1/models/active` (api.md 6.1) pins, persists, then unloads the previous model, so two are
  never resident. **The unload is deferred until that model is idle.** Every turn holds the tag it
  read through the `model_usage` registry for its whole run (tool-loop steps, voice reply, memory
  capture); without it a multi-step turn reloads the old model and, with `OLLAMA_KEEP_ALIVE=-1`,
  leaves two resident. Take the hold in the same synchronous step as `selected_model()` (no `await`
  between); a streamed turn's hold rides `_LeaseReleasingStreamingResponse`. Cleanup is bounded by
  `_CLEANUP_TIMEOUT_S` and skipped for a tag sharing the new one's digest.
- **`pin` verifies residency.** A `200` from `/api/generate` proves nothing (an unpulled tag, or an
  `*-mlx` tag on an Ollama without MLX, answers without loading), so `pin` re-reads `/api/ps` and
  raises unless the model is resident (exact compare; a matching digest counts).
- The selected model is pinned at startup in the background, bounded by `_PIN_TIMEOUT_S` (502 on
  expiry). `/health` answers at once; `/health/ready` reports the model as `loading`, `loaded` or
  `failed` with a fixed `code` (`timeout`, `not_pulled`, `not_resident`, `unreachable`, `error`),
  never exception text, since the route is peer-exempt. Another Ollama client can evict the model
  (the next turn pays a ~9 s load plus a ~17 s cold read), so a low-priority `residency` job
  (`main._run_residency_check`, every `SOTTO_RESIDENCY_INTERVAL_S`=60) reloads and anchors it when `/api/ps` lacks it,
  holding off `SOTTO_RESIDENCY_HOLDOFF_S`=600 after a check first sees another model. It unloads nothing and skips a locked store and autobump's agents-stopped flag. **The runner drops its whole prompt cache while idle** (Ollama's 1 s memory trim, no age rule; gone within 2 to 5 minutes on the mini), so the same job, with the model resident, anchors again once the last anchor is `SOTTO_KEEPWARM_INTERVAL_S`=60 old, judged at the nearest 60 s tick (wait minus half the interval; `_keep_prompt_warm`; not when the tool block changed, the caps re-anchor's job). Warm it costs under 1 s; over 5 s logs a dropped cache and doubles the next wait (cap 8x, one content-free INFO line per decision, a fast anchor resets). No setting stops the drop on the pinned engine.
- **The LLM backend streams over Ollama's native `/api/chat`, `think: false` by default.** With
  reasoning on, Gemma 4 takes about 7 s to the first spoken word. No field on the OpenAI-compatible
  endpoint disables it; only the native `think` flag does (about 60 ms). Thinking stays off unless
  `X-Sotto-Think` (`1`, `true`, `yes`; else `400 invalid_think` before side effects; ignored with
  `X-Sotto-Voice`) asks for it on a typed turn: `think: true` goes on every model round of that turn only, and `message.thinking` becomes `ThinkingDelta`, never reply text. Native tool calls arrive whole (arguments already an object, correlated by `tool_name`); OpenAI-shaped tool messages to `/api/chat` are `400` (agent-loop.md 4.1).

## Prompt cache layout (fragile, keep it)

On the mini, Ollama's MLX runner cannot rewind its KV cache for `gemma4:31b-mlx`. It resumes only
from a snapshot where a new prompt departs from an earlier one, or from its checkpoint at a
prompt's end minus 4 tokens; keeps at most 8 GiB (3 to 5 turns); and renders about 1,100 tokens of
tool declarations after the system text. A turn that departs where no snapshot exists re-reads
about 1,600 tokens, about 20 s to first word. Rules (agent-loop.md 7.1, 7.3):

- **The system message is byte-identical across modes and turns.** One shared persona
  (`agent.SYSTEM_PROMPT`); nothing per turn or per mode goes in it (two personas evict each other's tool blocks).
- **Spoken-delivery rules stay out of the persona.** They live only in the per-turn note; in the
  system message `gemma4:31b-mlx` stopped calling `send_sms` and falsely claimed texts were sent.
- **Per-turn values go at the end of the user message** as the `[sotto: <time>. Reply will be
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
  (`TurnContext.memo_generation`), so a racing delete cannot be written back. A future sync applier for memory records must clear it too.
- `prompt_anchor.py` sends one raw request after the startup pin, a switch, and a deferred unlock
  (`OllamaModelClient.anchor_boundary`: render, cut at the last system/user marker, add 4 filler
  tokens, so the runner's end-minus-4 checkpoint is the system turn's end; a memory trim can still
  remove it). A refusing backend falls back to two one-token requests (one warning); never log or
  raise rendered text. Anchors go through `models_rest.schedule_anchor` (a newer one cancels it;
  120 s bound) and use the default project's tools (another project is its own cache family).
  `prompt_eval_count` > 500 and `prompt_eval_duration` >= 3 s logs a "cold prompt" warning (MLX reports the full count on a hit).

## Tools

- Tool exposure is layered `tool_policy` rows: `turn_tools.apply_turn_tools` (text and voice) calls
  `resolve_turn_tools` (chat, then project, then global, else off), fills per-scope confirm
  overrides, and the `X-Sotto-Peer` id (normalized by `turn_tools.normalize_peer`). Only enabled
  tools are callable schemas; disabled ones reach the model as name and one-line description.
- A phone tool is enabled only by a global row; a narrower `True` is treated as inherit, so setting
  one `true` below global (policy `PUT` or project `tool_overrides`) is `422 invalid_tool_policy`.
  Override keys are checked against the registry (`422 unknown_tool`). Project overrides are
  `tool_policy` rows (`scope='project'`; `POST`/`PATCH /v1/projects` write them as a replacement);
  the `projects.tool_overrides` column is unread and unwritten.
- **Dispatch needs `SOTTO_TOOLS_ENABLED`** (default off; every deployment sets it). With no
  dispatcher every exposed tool goes into the catalog-only tier, so the model never gets a callable
  schema whose calls would be dropped. `tools.is_withheld` is the single `web_search` withholding rule.
- `knowledge_search` is `available=False` (in `DECLARED_TOOLS`, not `TOOL_REGISTRY`; policy says `unknown_tool`).
- **`SidecarControlChannel` (`tools_channel.py`) attaches eagerly** (lifespan starts it when dispatch
  and a sidecar socket are on; one `control.attach` always pending, 0.5 s to 30 s backoff). It holds the **newest stream per peer**: a reconnecting phone's stream replaces the old one, which is closed
  and fails its waiting invocations. A `tool.invoke` goes to the turn's own phone (`peer_id`, from
  `X-Sotto-Peer` via `TurnContext.peer_id`): only that peer's stream, waiting the attach budget, else
  `unavailable / phone_unreachable`, **never another phone**. A turn with no peer id (the Mac app's
  own chats) uses the stream only when exactly one phone is attached. A new `ToolDispatcher` or `ToolChannel` fake must accept `peer_id`.
- **Turn id scope.** The completion route binds `X-Sotto-Turn-Id` (api.md 7.7, `400
  invalid_turn_id` when malformed) as the `turn_id` of every `tool.invoke` and `turn.cancel`, opened
  inside the streamed body via `iterate_in_turn_scope` (a handler scope has exited by then). Breaking
  it silently sends the phone's spoken confirmations to the card.
- **A keyed turn is idempotent** (api.md 7.7, `main._run_routed_turn`): a repeat of a stored `(chat,
  turn id)` replays the stored reply before any tool or model work; same-key requests queue on
  `turn_gate.TurnGate` (30 s, then `503 busy_retry`), released by the response close hook, so a new
  exit path must release it. A rerun reuses a stored tool result (`turn_tool_calls`,
  `main._StoreToolLedger`) only when name and arguments match, auditing `reused=True`.
- **Caps gate** (tools.md 2.1, 4.3). `apply_turn_tools(..., caps_lookup=)` (main passes `main._caps_report`, over `SidecarControlChannel.prompt_caps_report`) reads the turn's phone report once at turn start. A policy-enabled phone tool
  whose capability is not granted moves to the catalog tier and into `TurnContext.permission_needed` (the prompt's "needs a permission
  on the phone" section, never OFF), unless the report lists it in `requestable` (only `tools.REQUESTABLE_CAPABILITIES`, today
  `phone_call`). The `_Caps` callable set is `granted | requestable`; every report accessor and the `invoke` backstop return it, while
  the `permission_grants` audit records raw `granted` only. **A peer that never reported is policy-only**; the backstop in `invoke`
  refuses an ungranted call. A mid-turn report does not change the running turn; `GET /v1/tools/policy/effective` stays policy-only. A
  None peer is the only attached phone.
- **A report lasts one connection, its prompt view longer.** A lost current stream drops the strict
  `caps_report` (dispatch), but `prompt_caps_report` (the gate, `_sole_gated`) keeps the peer's last
  report, and with no phone attached and exactly one remembered a peerless call uses it, so a flap or
  restart warms the block the phone's first turn renders (else a cold read, 17 s). A changed report is
  saved to the sealed `peer_caps` table (`_persist_caps`, capability keys only) and `_restore_caps`
  reads it at startup and unlock before the first anchor; a restored one grants nothing. Debug logs
  `anchor prefix` / `turn prefix` show the digests that must match.
- **Trap: the tool block is part of the prompt.** The anchor and warm jobs use the sole phone's report
  (no peer), so a grant change alters the block once (one cold prompt). `on_gated_change` (a change in
  `tools.gated_tools(prompt_caps_report(None))`, never while closing) calls `main._reanchor_for_caps`, a
  5 s settle timer (`_CAPS_SETTLE_S`); `_run_caps_reanchor` queues the `caps-reanchor` job
  (`_run_caps_warm`), never a scheduled anchor, so a live turn cancels it. It sends nothing with no sole
  report or when `warm_key` is `_anchored_warm_key` (a cold anchor of another block evicts the warm
  snapshot). `_anchor_once_unlocked` owes a locked-store anchor. `tests/test_caps_gate.py` compares real routes to the anchored block.
- **Template replies** (`fast_replies.py`, fast-path design sections 3 and 4): the loop ends a turn
  with one templated sentence, no second model pass, only when all hold: first model step, no text
  streamed, exactly one call to `set_timer`, `set_alarm`, `get_battery`, `toggle_flashlight` or
  `media_control`, a `low` spec with `requires_confirmation` false, an `ok` result after
  `_enforce_consent`, no project instructions, and the latest raw user message passes
  `screen_request`. A missed template costs a model call, a wrong one is a lie. `template_reply`
  returns None unless every field it reads from the tool's `ok` output is present, typed, in range
  and agrees with the call; changing a phone executor's output keys silently turns its template off.
  The veto list, screen rulings and reply vocabulary are locked to `docs/specs/fast-path.json` by
  `test_fast_path_contract.py`: edit both together, and the phone copies them. The screen reads the
  raw `ctx.history`, never the assembler's noted copy, or it would veto everything.
  A first round of only human declines with no text ends with `DECLINE_REPLY` ("Okay."), no model pass.
- Audit (tools.md 7.4): `SOTTO_AUDIT_RETENTION` (off by default) gates whether the log is built.
  Records are metadata-only unless `SOTTO_AUDIT_DEBUG` opts into PII (`GET /v1/audit/status`).
  Append-only. `ToolInvocation.source` is `mac` or `phone`.

### Web search

`SearxngBackend` (`search.py`) needs `SOTTO_SEARXNG_URL` (empty withholds `web_search`, and `GET /v1/tools` then reports
`unavailable_reason: "no_search_backend"` for it, derived from `is_withheld` via `unavailable_reason`). A weather
question also queries `engines=openmeteo` with just the place (only a bare name geocodes,
`weather_candidates`). No hits plus SearXNG `unresponsive_engines` raises `SearchBlockedError`, and
`web_search` returns `unavailable` / `search_blocked` (tell the user, do not retry; the activity row settles failed
as "Search engines did not answer"); answering engines with no hits stay `ok` and empty. SearXNG stamps forecast hours in naive local time, so compose pins `TZ=UTC`.

## Speech to text

- **A raw uplink is streamed, never buffered** (`audio.transcriptions`, audio.md 12.2): `audio/ogg; codecs=opus` or `audio/L16`
  goes through `transcribe_stream` as it arrives, with no temp file; `ClientDisconnect` cancels the upstream request. Multipart
  and `SOTTO_STT_STREAM=0` (whisper.cpp takes multipart only) buffer; multipart (not the phone) may spool a large part to a
  temp file closed at once. **A streamed body has no fallback:** 503 passes the recognizer's `Retry-After`. See `server/stt/CLAUDE.md`.
- `GET /health/ready` adds `stt_available` (health probe, 1 s bound). `prompt` is not forwarded, httpx's request log has its query stripped (`_StripQueryFilter`), and `run()` sets uvicorn `access_log=False`; a dev `uvicorn ...:app` needs `--no-access-log`.
  `x_sotto` has the recognizer's `rtf`, `decode_ms`, `speculative` and our `forward_ms`. Never log audio or text.

## Activity

- The loop yields an `ActivityUpdate` agent event; ids are deterministic (`ctx_notes`, `ctx_memory`,
  `think_<round>`, `tool_<round>_<index>`, `served`), so a client replaces by id. `ActivityCollector` keeps the
  settled items. Label and summary cap at 80 characters, detail at 4000.
- Tool labels come from the display functions in `tools.py` (`TOOL_DISPLAY`; `display_for` falls back to a generic
  one), which read only `ToolResult.status` and, for a phone tool, the Mac's own call arguments. **No label may
  carry a phone number:** a digit run of 3 or more becomes "a contact" or generic wording. Labels and details are
  never logged. A step that did not succeed reads "Couldn't <imperative>" ("Didn't ..." when declined); display
  functions return the bare imperative and `display_for` adds the prefix.
- `messages.activity` is a sealed (`EncryptedJSON`) column in the pinned sealed set. An errored or cancelled turn
  persists no assistant message, so a running item is never stored (`_turn_activity` turns a still-running one into
  failed "Interrupted"). Stored replay emits settled items but skips `served` (the phone draws it from the chunk model).
- `sotto.activity` events sit between the role-first and terminal chunks; stock OpenAI clients ignore them.
  Non-streamed `sotto_activity` is omitted when empty.

## Chats

- Chat API is data-and-rest.md 4.8 to 4.16 (delete cascades are Python-driven so SQLite and Postgres
  match). A turn with no `chat_id` creates a chat (api.md 7.3); `store: false` (api.md 7.5) creates
  nothing, reports `"chat_id": null`, and is never sent by sotto's own clients. A turn naming an
  existing chat runs in the chat's own current project and echoes that, whatever project it named (`main._named_chat_project`, api.md 7.3 rule 4);
  an unknown chat is `404 chat_not_found`, a project deleted mid-turn `404 project_not_found`.
- **Auto-titling** (api.md 7.6, `chat_titles.py`): the first stored message gets a stand-in title,
  then the model writes a short one after the reply. It swaps in through
  `ChatStore.replace_chat_title`, a compare-and-set on the stand-in, so a `PATCH` rename made
  meanwhile wins. The compare cannot see a rename to exactly the stand-in's words, so
  `chat_titles.pending_titles` (in-memory, set with the stand-in, ended when the turn ends however
  it ends) is marked renamed by the `PATCH` route under the lock the title write checks.
- The title call runs before `[DONE]` (the SSE `after_reply` hook; Ollama serializes requests) under the turn's `model_usage`
  lease, bounded by `_TITLE_TIMEOUT_SECONDS`; failure keeps the stand-in. Only the first turn titles
  (never the fused `/v1/voice/turn` or a local turn).
- **`PATCH /v1/chats/{id}` keys on presence** (pin, keep with `"hidden": false` only, share, move,
  title). An empty body is a no-op; a clear is an explicit `"title": null`. Naming the default
  project (or `null`) moves a chat into the default project, never into no project (a project-less
  chat cannot take a turn). A move on an unknown chat 404s before it can create the default project.
- **Sharing outside a real project is `409 chat_not_in_project`,** checked by the store on the locked row
  (`update_chat(..., default_project_id=)` raises `ChatNotInProject`). The argument defaults to `UNSET`
  and `shared=True` without it raises `TypeError` (a guessed None would let a default-project chat be
  shared), so every share passes it; the store does not know the default project. `ProjectOut.is_default`
  comes from `main.default_project_id()` (finds without creating); `main.default_project()` creates it.
- A turn with `X-Sotto-Origin: wake` (only `wake` valid, other non-blank is `400 invalid_origin`
  before any write) creates its chat hidden. Every stored user message calls `main.record_user_turn`
  (counts the turn, moves `last_activity_at`, promotes a hidden chat on a turn without the header
  or on its third, `PROMOTE_AFTER_USER_TURNS`). The fused `/v1/voice/turn` records an app turn.
- **Store lock order and SQLite.** A new store path must keep the SQL store's lock order (project
  row first; `sql_store` module docstring). On SQLite it must take the write lock before its first
  read (`sql_store._hold_sqlite_write_lock`): pysqlite opens its transaction only at the first write,
  so an earlier check read is unprotected. The in-memory store runs every write and table-walking read under one lock and returns copies.
  `SqlSyncStore.apply_change` does it with a no-op `UPDATE` of its own meta table (not `project`);
  never go back to retrying a `seq` `IntegrityError`. `db.make_engine` sets SQLite's 5 s busy timeout.
- Typed store refusals map in `errors.install_error_handlers`: `ChatNotInProject` `409`,
  `NotesWriteRefused` `409 notes_write_refused`, `InvalidChatOrigin` `400`, `StoreBusy` `503 busy_retry` (`Retry-After: 1`).
- **`POST /v1/local-turns`** (api.md 7.9, `main.post_local_turn`, `local_turns.py`): 422 before any
  write, then one `ChatStore.record_local_turn` transaction: claim `(peer or "", turn_id)` in
  `local_turns`, messages at the clamped `occurred_at` (reply +1 ms), activity only moves up, never
  `record_user_turn`. A lost claim deletes a chat it created; a chat delete drops `local_turns` rows.

### Project notes, sessions, extraction

- Projects carry short notes (`project_notes`, sealed like messages) that shared chats feed
  (data-and-rest.md; `NOTES_TOKEN_CAP` 600). The block frames notes as data (`NOTES_FRAMING`); tests
  that compare one build it with `tests/notes_block.py`.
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
- **Rules for a job:** safe to cancel at any `await` and to run again (a live turn cancels it and requeues
  it first); read `selected_model()` and take its `model_usage` lease when it runs, never at submit; make
  store calls through `background_work.store_call`, never a bare `asyncio.to_thread` or
  `run_in_threadpool` (a guard test covers `main.py` and `rest.py`): a cancel cannot stop a store call
  already in its thread, and the panic pause and a rotation wait on them. Nothing starts while the store
  is locked, and a panic stops the running job first (`main._pause_background_work`).
- **Pre-warm** (agent-loop.md 7.5): `POST /v1/chats/{id}/warm` and every REST write that changes a
  project's notes block queue a warm of the next turn's exact system message (`warm:` + SHA-256 via
  `prompt_anchor.warm_key`, or `warm-project:<id>`) from `main.warm_context`, which never freezes a
  block. The hooks live in the REST layer, so **extraction must call `main.submit_project_warm`
  itself after a write that changed notes.** A model switch requeues waiting `warm:` jobs.
- **Note extraction** (`note_extraction.py`, memory.md section 11): a lifespan scan queues
  `extract:<chat id>` for each shared chat in a non-default project quiet for `EXTRACT_QUIET_S` with
  a turn past its watermark; the job re-checks quiet when it runs. The chat is quoted as escaped
  data the prompt calls untrusted. Calls are tool-free, temperature 0.2.
- **`parse_extraction` is a defense in depth, not a guarantee.** `clean_note` keeps only short
  third-person facts (one line, 2 to 280 characters; a long note is dropped, not truncated) and
  rejects questions, headings, "you", injection phrases, rule or assistant-behavior words, directives
  aimed at sotto or the model, links, emails and paths, after NFKC normalization and a Latin or CJK
  allowlist. Retires are limited to unedited notes from that chat and `min(adds, 3)` per pass.
  `NotesWriteRefused` or `KeyError` mid-call is a debug log and no write. `enforce_cap` spares owner-edited notes.
- A job that sent the model any prompt queues the low-priority `reanchor` job (`main._run_reanchor`)
  in its `finally`, since the prompt may have evicted the owner's snapshot.

## Projects REST

- `PATCH /v1/projects/{id}` (data-and-rest.md 4.11) keys on presence: omitted leaves the value, a
  present value replaces it, a present `null` clears it (`model_fields_set`). `tool_overrides` is a replacement, not a merge.
- `DELETE /v1/projects/{id}` (4.12) cascades to chats, messages, chat- and project-scoped `tool_policy`
  rows and project-scoped memories (sync.md 9.1 ratifies it). The memory half is composed at the route (a
  separate store, not atomic). Order: check exists, tombstone every live toggle record, delete, sweep
  memories; tombstones first so a later 500 leaves no live switch, and a retry finishes the delete.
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
  sotto/ctrl/1` and checks the echo for logging only.
- The acceptor runs whenever `SOTTO_SIDECAR_SOCKET` is set, independent of `SOTTO_TOOLS_ENABLED`. It
  keeps one `control.attach` pending (0.5 s to 30 s backoff), runs the tool-policy backfill then
  reconcile under the hub's ordering lock, and hands each stream a `SyncSession` (`sync_hub` is shared).
- **Hub ordering.** Store calls run on worker threads, so the hub holds one ordering lock from a
  write's apply until its live batch is queued (batches reach a phone in `seq` order). Never hold it
  across a network write; an `on_applied` hook that calls `publish` raises. Pushes, publishes and
  hooks run detached so a cancelled caller cannot strand a committed seq.
- `SyncSession` (sync.md 5, 6): a pushed change must be stamped with the pusher's verified endpoint
  id (`updated_by` is the LWW tiebreak). A phone that stalls is aborted and left to re-drain. Only
  `ProtocolError` is answered `bad_request`, anything else `internal`. Hello registers with the hub
  then re-reads the log until nothing was skipped.
- **`tool_toggle` projection** (`tool_projection.py`): `project_change` writes the `tool_policy` row; a
  record older than its row is skipped; **a phone-authored record never lowers a confirmation**
  (authorship is `updated_by` against the Mac's current endpoint id, so a changed id makes older records
  phone-authored, the safe direction); an unregistered tool or unknown project stays in the log and is
  skipped; a phone tool switched on below global is not stored. `backfill_tool_policy` publishes rows the
  log lacks (stamped `row.updated_at * 1000`), so the first sync is the union of both sides;
  `reconcile_tool_policy` rewrites rows from toggle records alone, never chat rows.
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
- **Locked** (panic lock, or an encrypted store with no key): the passes wait and retry and the
  projection hook stands down. A panic pauses the acceptor through a registered closer; `POST
  /v1/unlock` resumes it and reruns both passes.

## Data at rest

- **Importing `orchestrator.main` opens nothing.** `store`, `memory_store`, `sync_store` and the
  audit log are `lazy.Lazy` holders (built by their `build_*` factory on first attribute access, once,
  under a lock), and the lifespan builds them at startup (`main._open_stores`) so a bad store config
  or a `SOTTO_STORE_REQUIRE_EXISTING` refusal still fails startup. A holder's `close` does nothing if
  it was never built. Its accessor is `resolve()` (never `get`, which would shadow `SyncStore.get`);
  a new holder method must not share a name with a wrapped store's. The memory closer goes through
  `_memory_stack` (`main._close_memory_stack`), not the `memory_store` holder, which nothing at startup builds. Never read a store
  attribute at module level in `main.py` (that builds it); register a lambda. A test may assign a
  ready object over any of these names (`tests/test_import_opens_no_store.py` guards the import).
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
  (`orchestrator_locked`), and sweepers skip while locked. An external script unmounts, not `diskutil`.
  `/v1/unlock` bumps the epoch each call, so the phone sends the key only to a locked Mac.
- **`panic.is_locked()` is derived:** the panic flag, or encryption on with no key held. A process that
  boots encrypted without `SOTTO_STORE_KEY` is locked from its first request (middleware 503,
  `/health/ready` 503, sync `hello` answered `locked`), so the phone's `StoreKeyDeliverer` sees
  `orchestrator_locked` and sends the key. `POST /v1/unlock` with a key clears it. Tests that call
  `crypto.configure(enabled=True)` without a key are locked; call `crypto.reset_for_test()` after.
- **The store can fail closed.** `SOTTO_STORE_REQUIRE_EXISTING` (off by default) arms
  `db.preflight_store`, which aborts when the SQLite store file is absent, so an unmounted relocated
  volume cannot make a fresh store on the boot disk. It checks the file, not the parent dir. Run (config-and-secrets.md 8.1).
- **Unlock proves the key** (`unlock_check.prove_offered_key`, before `panic.unlock`; the rules are
  config-and-secrets.md 8.2). The canary is one plain-`Text` `store_canary` row made with `crypto.encrypt_with_key`,
  so it reads while locked; the offered key is tried with `crypto.decrypt_with_key`, so the process key is never set
  until proven. A miss is `409 key_mismatch`: still locked, no key held, no epoch bump, the acceptor not resumed.
- **Adopt on first unlock.** With no canary the key must open real sealed data: `sealed_samples` reads the newest 8
  and oldest 4 well-formed envelopes from EVERY sealed column (`sealed_columns()`, from the model metadata; a test
  pins the list). Any sample opening accepts, none is `409`, no sealed value adopts. The canary is written before
  `panic.unlock` (a write failure is `500`, still locked). Traps: the prefix test is a `substr` compare and a
  candidate must be base64 of at least nonce plus tag (look-alike plaintext is never evidence); `EncryptedJSON`
  holds a quoted JSON string; the in-memory store seals nothing.
- **A damaged canary** falls back to the samples. A well-formed canary that fails needs 1+ samples and EVERY one to
  open (a consistent store repairs it by compare-and-swap, never mid-rotation: `409 rotation_in_progress`); a store
  mixing two keys is decided by its canary. If no key opens a corrupted canary plus every sample, delete the
  `store_canary` row, then unlock with the current key FIRST (adoption also accepts the retired one). **Stale keys
  are dropped, never held:** `key_rotation.held_key_is_stale(store)` applies these rules (no samples keeps the key)
  at startup (`_open_stores`) and on a keyless `/v1/unlock` (`400 key_required`); `/v1/rotate-key` over a corrupted
  canary is `500 rotation_failed` until a keyed unlock repairs it.
- **Key rotation** (`key_rotation.py`, `POST /v1/rotate-key`, api.md 9.3; in neither exempt set). The flag is
  claimed and `old_key` checked (`crypto.key_matches`) with no `await` between. The acceptor and background work
  pause; requests drain (30 s); the hub's detached writes (`SyncHub.wait_idle`) and every `store_call` thread
  (`wait_store_calls`, tracked until the thread ends even if its awaiter was cancelled) finish (10 s); a timeout is
  `503 busy_retry`. Then `crypto.pause_sealing()` makes `crypto.encrypt` raise `SealingPausedError`
  (`errors.is_sealing_paused` unwraps SQLAlchemy's `StatementError` into a retryable `503 rotation_in_progress`), so
  a straggler fails instead of sealing under the old key. `switch_key` lifts it and bumps the generation even when
  holding the key fails. After the commit every step is guarded and logged (`_release_after_rotation`, the parked
  prompt anchor), so the answer stays `200`; a failed key switch locks via `crypto.lock()` then a guarded
  `panic.lock()` (the flag keeps the middleware and acceptor refusing; `encrypt` with no key raises, never writes
  plaintext). A `500` is only `rotation_failed`. A sealing pause with no rotation running is lifted by the first
  refused seal in an HTTP handler only (`key_rotation.lift_stale_sealing_pause`, under the flag's lock; not a sync
  push). A panic is re-checked after the drain, after the wait, before the copy and before the commit.
- `ChatStore.rotate_sealed` is ONE verified transaction over `sealed_columns()` (raw `cast(Text)` reads, writes bound with `column.type.impl`); failure is `500 rotation_failed`
  and a rollback (an envelope under a third key never rotates: fix or delete that row). Engines set
  `hide_parameters=True`, so no driver error prints an envelope.
- **`RotationGate` is pure ASGI** (`BaseHTTPMiddleware` returns at the headers, while a streamed turn still uses the
  store): it counts requests to the end of the body and answers `503 rotation_in_progress`; a request the peer check
  will refuse passes uncounted and gets its 403. Sweepers and background work stand down on `in_progress()`.
  `/v1/unlock` is `409 rotation_in_progress` before it proves a key, and its hold runs under `key_switch_lock`
  against the generation read at its start, so a key proved before the commit is never put back after it (`/v1/lock` stays reachable). After the
  commit `_switch_key_after_commit` (skipped under a panic lock, re-locked if one raced it) then `panic.bump_epoch`.
- **SQLite copy `<store>.pre-rotation`** (`VACUUM INTO`, `0600`, sealed with the OLD key, never a symlink; Postgres
  has none) must not outlive a proven rotation. `POST /v1/rotate-key/confirm {"key"}` (api.md 9.3.1; peer-authenticated, not
  lock-exempt; checks the held key AND the live canary; no epoch bump or acceptor resume; `200` even with no copy) or an unlock that opens the canary deletes
  it; `{"probe": true}` (strict bool, extra fields rejected) runs the same checks, never deletes, answers `verified`. A restart changes nothing and every
  start warns while it exists. Any unlock with the new key deletes it before the backup if the phone has not
  confirmed. A second phone fails closed with `key_mismatch` until it restores from phone A's backup (config-and-secrets.md 8.2).
