<!--
SPDX-License-Identifier: AGPL-3.0-or-later
Copyright (C) 2026 SOTTO contributors
-->

# Tools that actually run: toggles over sync, hands-free confirmation

Date: 2026-10-30. Owner decisions are marked **(owner)**; calls the design makes without
the owner are marked **(design call)**. The current-state map this design argues from is
`.superpowers/sync-tools-map.md` in the main checkout (git-ignored), mapped against main at
a035708; file and line references below point there.

## Intent

The owner turns a tool on in the phone's Tools screen, says "hey Sotto, text Mom that I'm
on my way home", Sotto reads it back and asks "Send it?", the owner says "yes", and the
text goes. No tap. The same holds for a timer, a web search, a call. Today none of that
works: every turn has zero callable tools.

Why it is broken today (each is load-bearing, all must be fixed):

1. The phone's toggles never leave the phone. They are written as `tool_toggle` records to
   the phone's `sotto/sync/1` outbox, and nothing on the Mac serves that protocol: the
   sidecar does not advertise or route the ALPN, and the orchestrator never runs a
   `SyncSession`.
2. A turn would not read them anyway. Text and voice turns take tools from
   `resolve_tools(project.tool_overrides)`, which treats every tool not overridden in the
   turn's project as off. The `tool_policy` table and its layered resolver
   (`resolve_tool_enablement`) have no production caller.
3. Tool calls are dropped. `SOTTO_TOOLS_ENABLED` is set in neither deployment, so the
   orchestrator has no dispatcher and silently discards every call the model makes.
4. Every orchestrator start creates a new "default" project (`_default_project` caches the
   id in memory only), and every phone turn lands in it.
5. High-risk tools (texting, calling) can never be approved: the phone's
   `ToolConfirmationCard` has no host, so a confirmation always times out after 120 s.
6. "Mom" is not a phone number. `send_sms` and `place_call` dial the `to` argument as given;
   nothing resolves a contact name, and the app does not hold `READ_CONTACTS`.
7. The phone Tools screen hardcodes 9 tools, so web search and most others cannot be
   turned on from the phone. Web search also has no backend (no SearXNG, no
   `SOTTO_SEARXNG_URL`).

## Goals

- A tool toggled on the phone is callable in the next turn, text or voice, and executes.
- Toggles travel the designed path: `tool_toggle` records over `sotto/sync/1`, projected
  onto the Mac's canonical `tool_policy` rows, layered chat > project > global per tools.md
  4.2, and edits made on the Mac show up on the phone.
- High-risk actions are confirmed by voice when the owner is talking to Sotto, and by a
  card when typing. Silence cancels.
- Contact names resolve on the phone.
- Web search works through a self-hosted SearXNG.
- Acceptance (owner-visible): on the phone, enable "Set a timer", "Send SMS" and "Search
  the web"; by voice, "set a timer for two minutes" sets it with no prompt; "text Mom that
  I'm on my way home" is read back, "yes" sends it, "no" or silence does not; "what's the
  weather in Lisbon today" answers with current conditions from the Open-Meteo engine, and
  "who is the current prime minister of Portugal" answers from a web search. The same toggles show their state on the
  Mac, and turning one off on the Mac turns it off on the phone.

## Non-goals

- Syncing projects, chats, messages and memories from the Mac to the phone (the change-log
  write-through, sync map section F). **(owner)** Tools first; that is its own project.
- A durable Room mirror for the phone's sync state. **(design call)** The phone's
  DataStore stays the durable copy of its toggles (with timestamps, below), and the
  in-memory mirror is rebuilt each launch. Filed as a follow-up.
- The compose-time capability gate (`resolve_exposure` with the `caps.report` set). It
  needs the eager control acceptor below to be proven first. **(design call)** Ship
  policy-only; the dispatch-time backstop already refuses a call the phone reports as
  ungranted. Follow-up.
- Enabling a phone tool only at project scope. `tool.invoke` carries no project, so the
  phone veto can only check global state. **(design call)** v1: the phone veto checks the
  global toggle; a project may turn a tool off, not on, for phone tools. Follow-up issue.
- The Android 14 foreground-service time budget for `ToolLoopService` (~6 h/day). Follow-up
  issue.

## Anti-goals

- No tap required for a voice-initiated action. **(owner)** "That defeats the whole
  purpose because it's supposed to be hands free."
- No high-risk action without a recorded approval (tools.md 5). Voice approval is an
  approval; silence and anything unclear are not.
- No new internet-facing surface on the Mac. SearXNG binds loopback only.
- Sync must not widen trust: an unpaired or revoked peer gets zero bytes through the sync
  ALPN, exactly as on the control ALPN.
- No shortcut route for toggles that bypasses the change log once projection is live (a
  write that bypasses the log is clobbered by the reconcile).

## Constraints

- Never use em dashes anywhere. Every PR updates CLAUDE.md. Conventional Commits with no
  co-author trailer. Never commit to main. Do not upgrade the mini's Ollama past 0.32.5.
- The phone mic privacy toggle stays off during device testing (tap Cancel on "Unblock
  device microphone?").
- Sidecar: run `cargo test` (not only `--lib`); the integration tests catch framing issues.

## Design

### 1. Tools on, and a correct resolver (Mac)

- `SOTTO_TOOLS_ENABLED=1` is set by both deployments: the mac-app orchestrator
  `ServiceSpec` and the `deploy/mac-mini` plist template (plus `sotto-mini.env.example`).
  The code default stays off for a bare dev run. **(design call)** The per-tool toggles,
  all off by default, remain the real gate.
- One per-turn helper resolves tools for text and voice turns (replacing the two
  `resolve_tools(project.tool_overrides)` calls): a new
  `ChatStore.resolve_tool_policy(project_id, chat_id)` returns the enabled map and the
  per-scope `confirm` maps in one read, layered chat > project > global > off over
  `tool_policy`. The helper fills `ctx.enabled_tools`, `ctx.disabled_tools`,
  `ctx.confirm_overrides_{chat,project,global}` (never filled today) and `ctx.peer_id`
  from `X-Sotto-Peer`.
- `project.tool_overrides` stops being a second source of truth. **(design call, matches
  tools.md 4.2)** An Alembic migration (both backends) copies existing overrides into
  project-scope `tool_policy` rows; `PATCH /v1/projects/{id}` `tool_overrides` writes rows
  (an absent key deletes the row, meaning inherit); `ProjectOut.tool_overrides` stays as a
  derived read for API compatibility. The sync `project` record derives `tool_overrides`
  from the rows; sync.md 7.1 and 9.1 are updated to say so.
- `_default_project` reuses the oldest existing project named `default` instead of
  creating one per start. **(design call)** Existing duplicates are left in place, not
  merged or deleted (the mini holds seven, none with overrides).
- Phone tools cannot be switched on below global scope. **(design call)** `tool.invoke`
  carries no project, so the phone vetoes anything its global toggle has off. The resolver
  therefore treats a chat- or project-scope "on" for an `executor: phone` tool as inherit
  (an "off" still applies), and the Projects pane offers only Default and Off for phone
  tools, with a one-line note. Mac tools (web search) layer fully.
- Chat-scope rows stay Mac-only. **(design call)** The wire has no chat scope (sync.md
  7.4), so `PUT /v1/tools/policy` with `scope: chat` keeps writing its row directly, and the
  projection, backfill and reconcile touch only global and project rows.
- `web_search` is unavailable (withheld from both tiers, like `knowledge_search`) when
  `SOTTO_SEARXNG_URL` is unset.
- `GET /v1/tools/policy?scope=&scope_id=` returns the stored rows and the effective value
  per tool, so the mac-app shows what is actually on. The Projects pane's third state reads
  "Default (on)" or "Default (off)" from it. `GET /v1/tools` stays enablement-free.

### 2. The sync wire (sidecar, Rust)

- `SYNC_ALPN = b"sotto/sync/1"` is advertised and routed in the same change. The ALPN
  router becomes an exhaustive match whose default closes the connection with
  `unknown_alpn`; nothing falls through to the HTTP data bridge any more.
- The control-stream accept is generalized to `handle_app_stream_incoming(conn, kind)`,
  `kind` in {Ctrl, Sync}, keeping every existing guarantee: allowlist and revoked check
  under the trust lock, `last_seen`, `register_live` (so `trust.revoke` tears a sync stream
  down), the uni-stream ack, the `accept_bi` deadline. One queue and one attach receiver per
  kind, so a sync stream can never reach the tool channel or the reverse.
- `control.attach` gains an optional `alpn` parameter (absent means ctrl, so existing
  callers are unchanged) and echoes it in the result. It stays listener-only on the 0600
  socket.
- Fix the orphaned attach waiter: an attach whose local client has gone away stops waiting
  and never consumes the next phone stream.
- Tests: an unpaired peer on the sync ALPN is refused with zero bytes reaching any
  consumer; a revoked peer's live sync stream is torn down; attach with `alpn` sync
  receives only sync streams; a non-HTTP byte stream on an unknown ALPN is closed. The
  smoke harness and transport.md 2.6 and 10 are updated (2.6 also gains the missing
  `control.open` and `control.attach` entries).

### 3. The sync acceptor and the toggle projection (orchestrator)

- `SidecarClient.attach_stream(alpn)` returns a `SyncStream` implementing
  `SyncStreamLike` with the sync framing (8 MiB, not the 1 MiB control framing).
- A `SyncAcceptor` started in the lifespan whenever `SOTTO_SIDECAR_SOCKET` is set
  (independent of `SOTTO_TOOLS_ENABLED`): attach, hand the stream to
  `SyncSession(sync_store, device_id=<Mac endpoint id from the sidecar hello>,
  hub=sync_hub).serve(stream)` as a tracked task, attach again. It retries until the
  sidecar is up (launchd does not order agents), backs off on failure, and closes every
  session on shutdown and on panic lock; while locked a new stream's `hello` is answered
  with an error and closed.
- `SyncSession` rejects a pushed change whose `updated_by` is not the stream's verified
  peer id, and runs store calls off the event loop.
- Projection: every change the log accepts as the winner (from a push, from
  `SyncHub.publish`, and each cascade entry) that is a `tool_toggle` is projected onto
  `tool_policy`: `tool:global:X` to the global row, `tool:<project uuid>:X` to the project
  row; upsert sets `enabled` and `confirm` (`default` stored as null) with
  `updated_at = ms / 1000`; a delete removes the row (inherit; a new
  `ChatStore.delete_tool_policy` on both backends). LWW is decided by the log only. An
  unregistered tool id or a project the Mac does not have is kept in the log, not
  projected, and logged.
- Every Mac-side `tool_policy` write goes through the log: `PUT /v1/tools/policy`, the
  Projects pane PATCH and project delete (tombstones for its toggles) build a `Change`
  (`updated_by` = the Mac id, `updated_at` = now in ms unless the body gives one,
  `confirm` carried from the existing record when omitted) and `sync_hub.publish` it.
- Startup: a one-time backfill publishes every existing global or project `tool_policy`
  row that has no log record, then an idempotent reconcile rewrites `tool_policy` from the
  log's `tool_toggle` records (the log and the store are separate engines, so a crash
  between apply and projection must self-heal).
- The control channel attaches eagerly in the lifespan (it keeps one attach pending), and
  the newest stream from a peer replaces an older one. This fixes the dead-stream and
  first-call-timeout hazards the map found.

### 4. The phone

- Toggles carry time. `ToolPolicyStore` stores `enabled`, `updated_at` (ms) and `confirm`
  per tool, not only a set of enabled ids.
- First sync: on if on anywhere. **(owner)** The mini already holds 15 global rows the owner
  switched on from the mac-app on 2026-07-30, and today's phone store cannot tell "turned
  off" from "never touched". So the DataStore migration stamps only the tools the phone has
  on (with the migration time) and records nothing for the rest; the first drain pulls the
  Mac's rows (once PR 3 has backfilled them into the log) and applies the ons to DataStore.
  The result is the union, with no choice from either side lost. From then on the newest
  edit on either side wins.
- Seeding: after each launch's first drain, every DataStore toggle whose state or
  timestamp differs from the mirror is written through the outbox with its stored
  timestamp. LWW then settles each tool on its newest edit, phone or Mac.
- Inbound: a pulled `tool_toggle` (global scope) that wins is applied to DataStore, so the
  Tools screen and the local veto reflect edits made on the Mac. **(design call)**
- `SyncToolPolicyWriteThrough` carries `confirm` from the stored record instead of
  hardcoding `default`.
- The Tools screen renders from the Mac's `GET /v1/tools` catalog (grouped by risk, with
  each tool's permission), instead of a hardcoded list, and falls back to the last fetched
  catalog when the Mac is unreachable. Web search, battery, media, clipboard and the rest
  become toggleable. **(design call)**
- Contacts: a `ContactResolver` (READ_CONTACTS, requested when the owner enables
  `send_sms` or `place_call`, reported as a capability in `caps.report`) resolves `to`
  when it is not a phone number: exact display-name or nickname match first, then a unique
  case-insensitive prefix. No match fails the call with `bad_arguments` and a message the
  model can say ("I couldn't find Mom in your contacts"). More than one match (two
  numbers, or two contacts) is never guessed: the call fails with a new `ambiguous` error
  whose message lists the choices by label ("Mom (mobile)", "Mom (home)", "Mom Smith
  (mobile)"), the model asks the owner which one, and the owner's answer is a new turn
  whose call names the number. **(design call)** This works the same with or without a
  confirmation, keeps confirmation a plain yes or no, and needs no change to the
  confirmation protocol. tools.md 3.6 gains the error code.
- A spoken question keeps the conversation open. When a voice reply ends in a question
  (the model asking which number, or anything else), the wake overlay and in-app voice mode
  reopen the mic for the answer (with the earcon) instead of closing the session. If the
  voice loop already does this, the builder confirms it with a test.
- Confirmation, hands-free. **(owner: ask out loud)** When a `tool.invoke` arrives with
  `requires_confirmation` and a voice session is active (the wake overlay or in-app voice
  mode), the voice loop:
  1. speaks a read-back built on the phone from the tool and its resolved arguments, for
     example "Text Mom: I'm on my way home. Send it?" (calls: "Call Mom's mobile?"),
  2. plays the listening earcon and opens the mic (half-duplex, as today),
  3. classifies the answer with a small pure, unit-tested matcher: yes, yeah, yep, send,
     send it, do it, go ahead, call, sure, OK approve; no, nope, cancel, stop, don't,
     never mind deny; anything else is asked once more ("Sorry, send it or cancel?");
     a second unclear answer or 8 s of silence denies,
  4. sends `tool.confirm_decision`, and says "Sent." / "Cancelled." only through the
     model's normal reply after the tool result.
  With no voice session active, the conversation screen hosts `ToolConfirmationCard`
  (Approve / Cancel) and the existing ActionNeeded notification opens it. Both paths feed
  the same `ToolConfirmationController`, so a late tap and a spoken answer cannot both
  decide. The 120 s Mac-side budget stays.

### 5. Web search

- SearXNG runs on the mini in Docker, published on `127.0.0.1:8888` only, with
  `search.formats: [html, json]`, a random `server.secret_key`, `limiter: false`,
  `public_instance: false`, `outgoing.request_timeout: 3`, and only DuckDuckGo, Brave,
  Mojeek, Wikipedia and the Open-Meteo weather engine enabled (no Google or Bing).
  **(owner)** Queries leave through the mini's network route, which is the owner's Proton
  VPN while it is on. `SearxngBackend` maps a weather answer (SearXNG's `answers` or
  `infoboxes`, whichever Open-Meteo fills) into the result list so the model sees current
  conditions, with a test over a recorded SearXNG response.
- `SOTTO_SEARXNG_URL=http://127.0.0.1:8888` is set in the mini plist and is a mac-app
  Settings field (empty means unset). The compose file for SearXNG and its settings live
  in `deploy/searxng/`, and config-and-secrets.md documents both variables.

## PRs, in order

Each PR is independently testable and merges green before the next depends on it.

1. **Mac resolver** (section 1, plus the mac-app plumbing of `SOTTO_TOOLS_ENABLED` and
   `SOTTO_SEARXNG_URL`). After it, a tool enabled from the mac-app Settings works.
2. **Sidecar sync wire** (section 2). Can be built in parallel with 1.
3. **Orchestrator sync acceptor and projection** (section 3). Needs 1 and 2.
4. **Phone** (section 4). Needs 3 for the end-to-end path; its pieces (timestamps,
   catalog screen, contacts, voice confirmation) are unit-tested against fakes first.
5. **SearXNG deployment** (section 5). Can land any time after 1.

The acceptance in Goals is run on the real phone and mini after PR 4 and 5 are deployed.

## Left to the builder

Names of new modules and helpers, the exact read-back phrasing beyond the examples, the
yes/no word lists beyond the examples (keep them short and unambiguous), the catalog
cache format, and the SearXNG image tag (a pinned version, at least two weeks old).

## Follow-ups to file

Room mirror and durable outbox; compose-time capability gate; project-scope enablement of
phone tools; Android 14 foreground-service budget; full write-through of projects, chats,
messages and memories; `app_control` and `set_location_mode` executors.
