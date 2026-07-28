# CLAUDE.md

Guidance for Claude Code and other agents working in this repository. This is the
canonical project guide. `AGENTS.md` points here.

## What Sotto is

A fully private, self-hosted voice assistant and chatbot. A GrapheneOS Android phone
is the microphone and the hands; a Mac mini at home is the brain; a direct,
end-to-end-encrypted peer-to-peer link (iroh, dialed by the Mac's public key, with a
self-hostable relay fallback) is the only network hop between them. No third-party AI provider ever sees the audio, the
text, or the intent. Off-network, a small on-device model still answers.

Read [`docs/index.html`](docs/index.html) (published at https://sotto.doyled-it.com)
for the full design and the reasoning behind every decision. When you implement,
follow the contracts in [`docs/specs/`](docs/specs/) (API and SSE shape, DB, transport,
agent loop, audio, tools, memory, sync, config, test tiers): those are the source of
truth for interface detail. The design page is the intent; when it and the contracts
or this file disagree, the design page wins and the other should be corrected.

## Current status

All seven phases (0-6) are on `main`, promoted from their stacked `milestone/phase-N`
branches: the Phase 1 server text loop, the Phase 0 iroh transport (a Rust `sidecar/`
crate plus the orchestrator sidecar client), the Phase 2 Android client (`app/`), the
Phase 3 voice loop and the SwiftUI `mac-app/` supervisor, the Phase 4 tool/consent/audit
system, the Phase 5 packaging surface (Dockerfiles, compose, CI, AGPL headers), and the
Phase 6 global-memory modules. Each phase was reviewed and its findings fixed before
promotion. Most work is produced by the autonomous engine (see "How this repo builds
itself"). The version lives in `VERSION`, do not read a number off this file.

The Mac brain (orchestrator + sidecar) is substantially complete and wired end to end:
the tool dispatcher and audit log run on the live `/v1/chat/completions` endpoint, memory
recall is injected into both text and voice turns with the capture (propose) path riding
the SSE stream, a durable `SqlMemoryStore` (sqlite-vec / pgvector) is the default, and the
Android dialer/pairing screens sit behind a real `SottoNavHost`. (Earlier drafts of this
file listed those five as gaps; they are closed. Memory is spec-correct off by default.)

Known completeness gaps (present but not wired end to end, hence pre-1.0) now cluster on
the **phone edge** and in **packaging**:
- Tools: the phone half is partially wired. The `ToolLoopService` foreground service now
  runs the `ToolLoopController`, which opens the `sotto/ctrl/1` control stream to the paired
  Mac (via `MacPeerStore`), keeps it attached with reconnect, and pumps `tool.invoke` frames
  through a single `ToolInvocationHandler` (emitting the opening `caps.report`); results are
  written back (#251). The native `send_sms` executor is the first real device action, wired
  into the `DeviceToolExecutorRegistry` and gated behind per-use confirmation (#252). Every
  other non-Shizuku phone tool now has a native `DeviceToolExecutor` too (place_call, timers
  and alarms, calendar read/write, notifications, the intent tools, clipboard, battery, media,
  flashlight), each seam-mocked and unit-tested, and the Shizuku `toggle_setting` executor is
  registered (#254). The Tools toggles now persist in a DataStore-backed `ToolPolicyStore` (the
  loop's local veto and the Tools screen read one shared instance) and are now replicated to the
  Mac as `tool_toggle` change records on the phone `SyncEngine` (sync.md 7.4, #285), which retired
  the interim one-way `TunnelingToolPolicyClient`; the orchestrator's `PUT /v1/tools/policy` route
  stays only until the Mac half of the sync path is reachable (see the sync bullet below), and the
  two converge on the same row by last-write-wins on `updated_at`. The orchestrator records each
  `caps.report` to the `permission_grants` audit
  trail (#253). The `caps.report` `granted` list is now the live `CapabilityProbe` (runtime
  permissions, the notification-listener binding, the Shizuku grant), re-emitted whenever a grant
  moves, and the Tools screen requests a tool's runtime permission when you enable it, so an
  enabled + granted tool finally passes the gate and executes end to end (#268). The audit trail now
  carries its retention + privacy layer (#237, tools.md 7.4): `SOTTO_AUDIT_RETENTION` (off by default
  and recording nothing, a `30m`/`24h`/`14d` window, or `indefinite`) gates whether the log is built
  at all, records are metadata-only (argument values null) unless `SOTTO_AUDIT_DEBUG` opts into PII
  content (an announced state, logged at startup and on `GET /v1/audit/status`), a background sweeper
  expires past-window rows, and the owner drives `GET /v1/audit/export` + `POST /v1/audit/clear` (the
  append-only trail has no per-record delete). Still open in the sibling parts of #240: `app_control`
  and `set_location_mode` (both Shizuku) have no executor yet (a call cleanly resolves `unavailable`).
- Chat: the orchestrator now owns the full chat-management API. Alongside the existing
  `GET`/`POST /v1/chats`, `PATCH /v1/chats/{id}` renames a chat and `DELETE /v1/chats/{id}`
  removes it, cascading to its messages and its chat-scoped `tool_policy` rows (the cascade is
  Python-driven so it is identical on SQLite and Postgres); both return the api.md `404` envelope
  for an unknown id (data-and-rest.md 4.8-4.9, part of #227). The app half of #227 is now wired:
  a transport-backed `TunnelingChatsClient` (list/create/rename/delete/messages over the same
  sidecar tunnel the completions client uses, via the shared `SidecarHttpExchange`) replaces the
  drawer's stub recents, and the drawer's `ChatRow` gives each real chat a long-press context menu
  and a three-dot overflow with Rename and a confirmed Delete; `ConversationViewModel` delegates
  create/delete/rename/select to a `ChatManager`, so New chat creates a real persisted chat and
  deleting the open chat resets to an empty New chat. The two completions specs no longer
  contradict each other on persistence (#248): api.md 7.3 always won (a turn with no `chat_id`
  creates a chat and echoes its id), data-and-rest.md section 6 wrongly called that case stateless
  and is corrected, and the real stateless path is now an explicit `store: false` request field
  (api.md 7.5) that creates no chat and writes no message, omitting `X-Sotto-Chat-Id` and reporting
  `"chat_id": null`. Sotto's own clients never send it. Still open: threading a `chat_id` through
  the completion turn so a sent message appends to the open chat rather than spawning a fresh
  single-turn chat per send (#227).
- Link status: the chat plane's offline banner and send-gating are real (#291). The conversation
  wires `ProbingLinkStatusSource` in place of `StubLinkStatusSource`: it answers "can this phone
  reach the Mac right now" by dialing a tunnel and asking the orchestrator for `GET /health`
  (`SidecarHealthProbe`), which is peer-exempt and proves sidecar plus dial plus orchestrator in
  one call. It retries on an exponential backoff (2 s to 60 s) while offline, never polls while
  online, and re-checks on demand: a turn the transport could not deliver, a turn the phone's edge
  model answered instead, or the offline banner's "Try now" all call `LinkStatusSource.recheck()`.
  A recheck that cuts a wait short does not advance the ladder (the skipped delay never elapsed,
  so counting it would make an impatient user reconnect slower), each probe is bounded by a 15 s
  deadline so a half-open link cannot wedge the status, and the loop runs on `Dispatchers.IO` since
  it reads the pairing state off disk. An unpaired phone is never probed and stays `Connecting`, so
  the composer keeps the "pair with your Mac" prompt instead of being gated. Note the phone probes
  rather than subscribing because
  the sidecar's dialer half of `peer.connected` / `peer.disconnected` is unbuilt (only the listener
  emits `peer.connected`; `peer.disconnected` is emitted nowhere), and because those events are
  per-connection while the chat data plane opens a tunnel per request, so subscribing would flap
  the banner around every message. `docs/specs/transport.md` section 2.6 now records both the gap
  and the peer-liveness semantics the dialer half should land with.
- Sync (`sotto/sync/1`, epic #280): both halves now exist as libraries, but the wire between
  them does not. The Mac has the canonical peer (change log with LWW on `updated_at`, tombstones
  and cascade deletes, the 90-day GC horizon, `full_resync`, `SyncSession`/`SyncHub`, #284) and
  the phone now has the mirror half (#285): a `sync/` package with the section 2.1 framing, the
  change-record codec, a `SyncMirror` (LWW apply, atomic batch-plus-cursor, dirty tracking,
  dead letters, buffered full-resync swap), a `SyncSession` that runs hello -> drain -> push ->
  live, and a `SyncEngine` reconnect loop the `ToolLoopService` runs alongside the tool link.
  `SyncProjectsClient` (which replaced `StubProjectsClient` in the production wiring) and
  `SyncToolPolicyWriteThrough` read and write that mirror. Still open: **nothing serves the
  ALPN yet.** The Rust sidecar accepts only `[data, pair, ctrl]` (`node.rs`), so a phone dial on
  `sotto/sync/1` is refused and the engine just backs off, and the orchestrator never constructs
  a `SyncSession` (no acceptor in `main.py`). Also open: the phone mirror is in-memory only, so
  it backfills from `cursor = 0` each launch (the Room mirror the spec calls for is a drop-in
  behind the `SyncMirror` seam); an applied `tool_toggle` is not yet projected onto the Mac's
  `tool_policy` row, which is why the interim REST route cannot be deleted; and `ProjectsClient`
  is still a one-shot suspend read, so the workspace samples the mirror at launch instead of
  observing `SyncMirror.snapshot`, and a backfill that lands afterwards does not repaint.
- Model management: the orchestrator side is wired (#226). `ModelRouter.set_active` overrides
  every tier with a single pinned model (routing still runs so the echoed alias stays honest),
  the `OllamaModelClient` gained native `/api/*` methods (`list_models`, `loaded_models`,
  `pin` via `keep_alive: -1`, streaming `pull`), and `models_rest.py` exposes `GET /v1/models`
  (the Sotto `{models, active, loaded}` shape), `POST /v1/models/active` (pin-then-persist), and
  `POST /v1/models/pull` (ndjson progress). The active model persists in a small JSON prefs file
  (`SOTTO_MODEL_PREFS_FILE`) read per turn and re-pinned on startup. The app side is now wired
  too (#226): the top bar's static `26B` label became a live `ModelPickerBadge` showing the
  active model (or "Auto"), tapping it opens a `ModalBottomSheet` listing the installed models
  with their residency, and a tag can be pulled from the sheet with a progress row and a
  completion notification (the `sotto_model_downloads` channel). `TunnelingModelsClient` drives
  the three endpoints over the iroh passthrough. Still open: a pull is collected in the picker's
  `viewModelScope`, so backgrounding the app far enough to kill the process cancels the collection
  and no completion notification fires (the server-side pull keeps running, and nothing persists
  the in-flight tag to re-attach on relaunch); a foreground service like `ToolLoopService` is the
  fix. The ndjson reader also has no read timeout and no real de-chunker, so it relies on the peer
  closing the connection to end a stream. The acceptance criteria needing a live mini (`ollama ps`
  residency, the post-pin first-token latency) are `test:hardware` and unverified.
- Voice: on-device STT/TTS on the phone is the canonical architecture (sherpa-onnx); the
  Mac fused `/v1/voice/turn` path is an optional, unused server fallback (spec ratified in
  #242). The live loop now streams TTS and supports barge-in (#241): a `StreamingSpeechSegmenter`
  hands each completed sentence of the streaming reply to `OnDeviceTts.startStreaming`/`submit`
  as the model generates, so the first words are audible before the reply finishes (the
  design's latency trick), and `VoiceModeScreen` keeps the mic live during Speaking so a
  confident onset (`BargeInDetector` over the recognizer's partial, with best-effort
  `AcousticEchoCanceler` on the capture) cuts off TTS and starts a new turn (hands-free
  automatically, push-to-talk by holding the button). The segmenter and detector are pure and
  unit-tested; tuning the barge-in threshold against real device echo cancellation is on-device
  (`test:hardware`) work not exercisable in CI. Hands-free invocation is now wired too (#288):
  a `WakeWordService` (a `microphone`-type foreground service, off by default) runs a
  `WakeWordListener` over sherpa-onnx's `KeywordSpotter` and the 3.3M-parameter gigaspeech KWS
  zipformer, so "Hey Sotto" opens a voice turn. Sotto uses that spotter rather than the
  openWakeWord / ONNX Runtime Mobile stack the epic sketched: sherpa is already the app's
  speech runtime, the phrase is an open-vocabulary line of BPE tokens in `kws-en/keywords.txt`
  (generated by `scripts/fetch-sherpa-models.sh`) rather than a per-phrase trained model, and it
  keeps a second inference runtime out of the APK. The microphone is exclusive, so
  `WakeWordHandoff` pauses the loop (awaiting the recorder's release) while voice mode or
  composer dictation captures; that handoff is reactive, so a brief overlap at the instant
  dictation opens is still possible, and a shared capture arbiter is follow-up work. The app now
  also claims the Android assistant role (#289): a `SottoVoiceInteractionService` (plus its
  session service and the `SottoRecognitionService` the platform descriptor insists on) makes
  Sotto eligible for `ROLE_ASSISTANT`, settings carries the request button and a live status
  card, and an assist gesture (long-press home, the power-button gesture, `ACTION_ASSIST` /
  `ACTION_VOICE_COMMAND`) latches an `AssistInvocations` entry in `MainActivity` that
  `AssistHandoff` turns into voice mode, the same one-claim, freshness-bounded path a wake takes.
  Holding the role is also what lets `OnDeviceTts` route replies as `USAGE_ASSISTANT` (it falls
  back to `USAGE_MEDIA` otherwise, since the mixer mutes assistant audio for a non-assistant app)
  and what lets the wake-word service foreground the app from the background. Note
  `SottoRecognitionService` declines every system recognition request: Sotto recognizes in-app
  through `OnDeviceDictation`, and serving other apps' `SpeechRecognizer` calls is separate work.
  Spotting accuracy against real rooms, the battery cost of always-listening, and the gesture
  itself (granting the role, long-press home) are on-device (`test:hardware`) checks.
- Off-network text: the on-device `gemma4:e4b` fallback is wired (#290). A paired phone whose
  Mac turn produces no content (dial failure, dropped stream, transport throw) reroutes that
  turn to Gemma 4 E4B on the phone through MediaPipe LLM Inference
  (`com.google.mediapipe:tasks-genai`, behind the one-method `OnDeviceLlm` seam), with the
  Gemma turn template and context trimming rendered on the phone (`GemmaPrompt`, since the
  orchestrator MUST NOT serve the `edge` tier). A turn that already streamed content is never
  rerouted (that would splice two models' answers), the transcript labels a locally answered
  turn, and an offline link no longer blocks the composer when the bundle is installed. An
  unpaired phone still gets the pairing prompt: it is mid-setup, not off-network. Still open:
  the multi-gigabyte `.task` bundle is sideloaded into `files/models/` (`EdgeModel`) because
  there is no in-app download yet (#226), and the fallback has no tool or memory access, so a
  local reply is model knowledge only. Answer quality and load latency on a real phone are
  `test:hardware` checks.
- Packaging: `package.sh` now stages the built iroh sidecar into the `.dmg` and defines
  the appliance's required fleet (orchestrator, sidecar, Ollama) versus the opt-in Mac
  speech services (Kokoro/whisper, not launched by default, absence not unhealthy) via
  `ManagedService.isRequired` / `ServiceSpec.defaults` (#244). Still open on #244: the
  orchestrator is only staged when `SOTTO_ORCHESTRATOR_BIN` points at a self-contained
  build (no PyInstaller build in the script yet), Ollama is resolved from its install
  path rather than vendored, and the clean-Mac smoke of a built `.dmg` is a human check.
- mac-app (brain surfaces): the workspace window now has a data-plane client to build on
  (#286). `mac-app/Sources/OrchestratorClient` speaks the orchestrator's two contracts: the
  projects/chats/messages REST surface (data-and-rest.md 4, including the `project_id=none`
  literal and the opaque page cursors) and the OpenAI-compatible completion surface (api.md 5
  and 8), with `stream(_:)` decoding SSE into `routing`/`role`/`delta`/`finished`/`usage`/
  `artifact` events, treating a stream that ends without `[DONE]` as a failed turn, and
  surfacing the echoed `X-Sotto-Project-Id` / `X-Sotto-Chat-Id` so a caller can persist the
  binding (api.md 7.4). Everything sits behind an `HTTPTransport` seam, so the unit gate drives
  the whole client with no orchestrator, no sidecar, and no network. **Note the transport
  shape**: the mac-app reaches the orchestrator on **loopback**, not through the `sotto/data/1`
  ALPN, because the Mac sidecar is the listener and its `tunnel.open` is dialer-only
  (transport.md 2.6); that ALPN carries the phone. What the mac-app does take from the transport
  is its identity, `SidecarPeerIdentity` reading the Mac's own EndpointId from the sidecar for
  the `X-Sotto-Peer` header, so the orchestrator's fail-closed peer check stays armed rather
  than being disabled with `SOTTO_ALLOW_MISSING_PEER`. The **Chats pane is now real** (#287):
  `SottoWorkspace` gained a `ChatsService` seam (with `OrchestratorChatsService` draining the
  page cursors behind it), a `ChatsModel` owning the list, the open transcript, the draft and
  one streamed turn, and the `ChatsPane` views (conversation list with rename/delete, bubbled
  transcript with tool/system asides, compose box that becomes Stop while streaming). A turn
  adopts the `chat_id` **and** the `project_id` the server echoes in the opening `routing`
  event and sends both on the next turn, which is what keeps the Mac out of the orphan-chat
  bug (#248) and out of a `404 chat_not_found` for any chat outside the default project
  (api.md 7.3). The turn is guarded by a token checked per event, so a Stop or a chat switch
  cannot let a buffered delta write into the conversation now on screen. Still open:
  Projects/Memory/Models/Devices remain placeholders (#281's siblings), the pane has no
  project filter or model picker, and it polls nothing: a chat created on the phone appears
  only on the next list refresh (a turn, or reopening the section).
- Transport (phone edge): the two pre-1.0 shortcuts are gone (#247). The hardcoded
  `DevMacPeer` bring-up peer is deleted, `SidecarHost` seeds no `dev-seed` trust entry (the
  sidecar treats an absent `trust.json` as empty and only the SAS ceremony writes trust), and
  `MacPeerStore` has no fallback: an unpaired phone has no dial target, so the conversation
  wires an `UnpairedChatCompletionsClient` that fails the turn with "pair in Settings" instead
  of dialing a peer the user never trusted. The chat clients resolve the peer per turn
  (`PairingAwareChatCompletionsClient` / `PairingAwareChatsClient`), since the conversation
  ViewModel outlives the trip to the pairing screen, and `PairingViewModel.connect` refuses a
  ticket that does not decode rather than committing trust with no `MacPeer` to persist.
  Pairing also scans now: `QrTicketScanner` (CameraX
  preview) feeds frames to `QrTicketAnalyzer`, which decodes the Mac's QR with ZXing
  (pure-JVM, no Play Services, so it works on GrapheneOS and the decode path is unit-tested
  off-device) and hands the ticket straight into the handshake; pasting the ticket is still
  there as the fallback.
- Sync: the Mac canonical peer landed (#284, sync.md 14). Three orchestrator modules carry it:
  `sync.py` (the `sotto/sync/1` wire: 8 MiB length-prefixed framing, the change record and its
  per-entity schemas, the id encodings, the last-write-wins comparison), `sync_store.py` (the
  canonical change log: `apply_change` / `changes_since` / `head` / `epoch`, tombstones with
  explicit cascade, the 90-day GC horizon and its watermark, over an in-memory backend and a
  SQLAlchemy one serving SQLite and Postgres from the `sync_records` + `sync_meta` migration),
  and `sync_engine.py` (`SyncSession`, one peer stream: hello/hello_ack with the `full_resync`
  decision, pull/batch, push/push_ack, ping/pong, error; `SyncHub`, the live fan-out of 6.3).
  The log is compacted (one row per entity id at its newest `seq`), which a mirror cannot tell
  from a full log because LWW is whole-record. Still open, all in #285: the sidecar has no
  `sotto/sync/1` ALPN yet, so nothing feeds `SyncSession` a real stream (it takes a
  `SyncStreamLike` port, the same shape the tool-control plane uses); the phone's Room mirror
  and cursor; retiring the interim `PUT /v1/tools/policy` route; and write-through from the
  existing REST and agent-loop writes into the change log.
- Transport (sidecar): the packaged `sotto-sidecar smoke` gate now exists and runs in CI
  (`scripts/sidecar-smoke.sh`, the `Sidecar (Rust)` job), covering transport.md 9.1
  steps 1 to 5, 7, and 8 against real listener/dialer/intruder processes (#246). Step 6
  (relay fallback) still needs a self-hosted `iroh-relay` the harness cannot start, so it
  runs only when handed `--relay-url` and is skipped otherwise; standing one up, plus the
  two-host run that makes step 7 required, rides with the cellular field test (#14, #93).

When in doubt about status, trust the open GitHub issues/milestones over this paragraph,
and keep this paragraph current (see "Keep this file current" below).

## Architecture, the short version

Two trusted devices, one link.

- **Phone (`app/`)**: the always-available voice client and the hands. Native Kotlin + Jetpack Compose. Claims the Android assistant role, captures audio, plays audio, runs tool calls as device actions (native APIs and the Shizuku bridge). A thin, smart client.
- **Mac (`server/` + `mac-app/`)**: a stateful inference server on the home LAN. Runs the models (Gemma 4 via Ollama/MLX, Parakeet STT, Kokoro TTS) and owns the canonical chat/project/memory store. The `mac-app/` SwiftUI app is a regular Dock app with a three-column workspace window (Chats, Projects, Memory, Services, Devices, Settings) plus a menu-bar companion that supervises the native services. Chats and Services are live surfaces; the rest are still placeholders. The workspace reaches the orchestrator over loopback through `OrchestratorClient`, never through iroh (that hop carries the phone). It carries the amber-on-near-black Sotto identity (the shared `SottoDesign` layer: tokens, Fraunces + Hanken fonts, the waveform/level-meter components), and pairs the phone over the local sidecar via the QR + SAS ceremony.
- **Orchestrator (`server/orchestrator/`)**: the Python FastAPI brain and the contract everything else is built around. The HTTP layer stays thin: routes in `main.py`/`rest.py`, streaming in `sse.py`, the agent loop in `agent.py`, the model-client boundary in `model/`, persistence behind `store.py` and `sql_store.py` (SQLite default, Postgres variant) with Alembic `migrations/`, config in `config.py`, tool registry in `tools.py`, error envelope in `errors.py`.

The voice assistant and the text chatbot are the same conversation engine with
different front ends. A voice turn is a chat turn whose input arrived as audio and
whose reply is spoken.

### Request lifecycle

Wake, capture until silence (VAD), ship compressed audio over the link. The Mac
transcribes (STT), reasons (LLM, optionally calling back to run a tool), then streams
spoken audio home (TTS). The key trick: **TTS streams**. The system does not wait for
the full LLM response; tokens pipe into Kokoro sentence-by-sentence so the first words
are audible while the model is still generating. The model is prompted for plain
speech only, no markdown, so nothing pollutes the spoken output.

### Repository layout

```
sotto/
├── app/                  # Android client (Kotlin + Jetpack Compose)
├── sidecar/              # Rust iroh transport sidecar (dial by public key, SAS pairing, trust store)
├── server/
│   ├── orchestrator/     # Python FastAPI service: agent loop, tools, voice, memory, sidecar client
│   │   ├── src/orchestrator/  # main, rest, sse, agent, model/, store, sql_store, tools, audit, voice, audio, memory*, sync*, embedding, vector_index, sidecar/
│   │   ├── migrations/   # Alembic (DATABASE_URL selects SQLite or Postgres)
│   │   └── tests/
│   ├── tts/              # Kokoro-FastAPI
│   ├── stt/              # whisper.cpp server (Parakeet runs native on the Mac)
│   └── docker-compose.yml
├── mac-app/              # SwiftUI Dock app + menu-bar supervisor (SottoDesign, SottoWorkspace,
│                         # TransportClient sidecar client, OrchestratorClient HTTP/SSE client)
├── deploy/               # compose.linux-nvidia.yml (full in-container GPU), ci-runners/ (self-hosted runner compose), sitrep/ (the live dashboard Worker)
├── docs/
│   ├── index.html        # design + docs site (GitHub Pages, sotto.doyled-it.com)
│   └── specs/            # implementation contracts: the source of truth when building
├── automation/           # the autonomous build engine (see below)
├── scripts/              # repo tooling (per-file AGPL license headers)
├── VERSION               # single source of truth for the project version
└── CHANGELOG.md
```

## How this repo builds itself

The roadmap is executed by an autonomous engine in [`automation/`](automation/),
usually running on the Mac mini. Understand this before touching the repo, so you work
with it, not against it:

- Work is GitHub issues grouped into milestones (Phase 0-6). `automation/next_issue.py` picks the next ready issue; `automation/STATE.json` is the kill switch (`paused`) and a milestone floor that falls through to later phases as each drains.
- Each issue is implemented on a `feat/...` branch, then merged into a **stacked `milestone/phase-N` integration branch** (phase-N is branched off phase-(N-1)), never straight to `main`. The repo allows **merge commits only** (squash and rebase are disabled in its settings), so `run_engine.sh` merges with `--merge`; do not switch it to `--squash`/`--rebase`, those calls fail and halt the engine. Before shipping, `run_engine.sh` fast-forwards the target `milestone/phase-N` to `main` when it carries no unpromoted commits, and at the start of a run it reconciles (merges) any of its own PRs that went green after the ship poll window, so a PR that landed on `main` directly does not leave the branch stale and a late-green PR does not orphan.
- Promotion `milestone/phase-N -> main` is a **human-reviewed, non-blocking** PR: the engine keeps building the next phase without waiting for the review. **Issue-closing happens here, not on the feat PRs.** A feat PR merges into a milestone branch, which is not the default branch, so its `Closes #N` does nothing; the issue stays open. So feat PRs reference their issue as `Part of #N`, and the **promotion PR body lists `Closes #N` for every issue the milestone completes**, which auto-closes them when it merges to `main`. Do not hand-close milestone-merged issues; let the promotion close them.
- **A milestone branch is promoted when its milestone is complete**, meaning every open issue in it is `status:done` or an epic whose sub-issues are all finished. `automation/promote_milestone.sh <N>` enforces that rule: it refuses to open the PR while anything else is open (listing the blockers), and otherwise opens `milestone/phase-N -> main` with the `Closes #N` list built from the finished issues, assigned and labeled. `--dry-run` prints the body and changes nothing, `--all` reports every milestone's readiness, `--auto` hands the merge to GitHub once the checks pass, and `--force` promotes a branch whose milestone still has a tail (the `Closes` list then covers only the finished issues, so the tail stays open). Merging remains the human review point; the script never merges by itself.
- Non-trivial engine decisions that want human eyes are logged in pinned issue **#98** (the Decision Log).
- Start with `automation/README.md`, `FLOW.md`, and `playbook.md`. Respect the `status:*` labels and the branch model; do not hand-edit `VERSION` (the release workflow owns it) or race the engine on an in-progress issue.

## Build and test

Run the gate for the component you touch; the Python one matches the required CI
(`.github/workflows/ci.yml`).

```bash
# server/orchestrator (Python 3.13+, uv) - the required gate
cd server/orchestrator
uv sync --extra dev
uv run ruff format --check .
uv run ruff check .
uv run pytest                 # defaults to -m 'not gpu': no model, GPU, or network needed

# live model-serving tests (fast tier), self-hosted Mac only (ci-gpu.yml)
uv run pytest -m gpu          # needs a real Ollama with the fast tier pulled

# iroh sidecar (Rust):   cd sidecar && cargo fmt --check && cargo clippy --all-targets -- -D warnings && cargo test
# app (Kotlin):          cd app && ./gradlew ktlintCheck detekt test
# mac-app (Swift):       cd mac-app && swiftformat --lint . && swiftlint && swift test
```

On `main`, the required checks are the `ci.yml` **`CI gate`** job and **`CLAUDE.md updated`**.
`CI gate` is an aggregate: it depends on every component gate (the always-run Python gate plus
the path-filtered Rust, Android, Swift, relay, integration, and docs gates) and passes only if
each one either succeeded or was skipped as not-applicable, so a single required status enforces
exactly the gates a change actually triggered. Auto-merge on a `main` PR waits on it. `ci-gpu.yml`
is a supplementary, hardware-backed signal that runs on the self-hosted mini when it is online.

## Conventions

- **Python**: use `uv` for everything (`uv add`, `uv run`). `ruff` is the source of truth for formatting and linting. Target 3.13+. Modern typing only (`list[T]`, `dict[K, V]`, `str | None`, `type` aliases). Google-style docstrings with an **"Arguments:"** section (not "Args:"). Type hints in signatures, never in docstrings. Keep the HTTP layer thin; the agent loop, model client, store, and tools live in their own modules (see Architecture).
- **Naming**: name a component by its local role. The orchestrator package is `orchestrator`, not `sotto_orchestrator`; the repo already implies `sotto`. Do not redundantly prefix package, module, or directory names with the project name. A distribution/artifact name may keep the prefix (PyPI dist `sotto-orchestrator`) since that context is lost once packaged.
- **Kotlin** (`app/`): Jetpack Compose + Material 3, unidirectional state (MVI). A ViewModel exposes one immutable `UiState` as a `StateFlow`; one-shot effects travel on a separate event channel. The voice loop is an explicit state machine (Idle, Listening, Transcribe, Thinking, Speaking, Executing) where every active state owns a coroutine scope so a barge-in tears it down and returns to Idle. A client that speaks the data plane must reuse `transport/SidecarDataPlane` for the `hello` + `tunnel.open` handshake and the HTTP request framing rather than copying it again (the models and tool-policy clients do; `TunnelingChatCompletionsClient` still carries its own copy for the SSE path).
- **Prose**: no em dashes anywhere (comments, docs, commit messages, issue and PR text). Use a period, comma, or parentheses instead. This applies to anything you write, including text drafted by subagents.
- **Branding**: the product name is **Sotto** in prose (the CLI, binary, package, and repo stay lowercase `sotto`; the `SOTTO_*` env-var prefix is unchanged). The wordmark may be stylized all-caps (the Mullvad model: "Sotto" in sentences, a caps logotype), so the design-site hero, nav, and UI-mockup labels keep `SOTTO` while all prose uses `Sotto`. No trailing period in the wordmark. The canonical palette is a warm **amber `#FFB454` primary on a near-black `#0B0D10` canvas**, with teal `#5FD3C4` as the connected/safe secondary and coral `#FF8C6B` for sensitive/error states (system UI only, never in the logo). The Android theme (`SottoTheme`/`Color.kt`) and the design site (`docs/index.html`) must stay in sync on this; earlier drafts had the app on a deep-teal canvas with teal primary, which was wrong.
- **Logo**: the real logo is in [`brand/`](brand/) (a designer delivery, cleaned), a "shush in a speech bubble" mark: a finger-to-lips profile as negative space inside a chat bubble whose three dots are amber. `brand/README.md` is the guide; `brand/*.svg` are the source of truth and `brand/build-icons.sh` regenerates the raster outputs. The mark confirms the palette (`#FFB454` amber; the wordmark is cream `#E9E5D9`, the mark silhouette the slightly warmer `#E8DDCA`), so the amber hex is now settled, not a placeholder. It is wired into the macOS app icon (`mac-app/Resources/AppIcon.icns` via `CFBundleIconFile` + `package.sh`), the Android launcher (`ic_launcher_foreground` / `ic_launcher_monochrome` VectorDrawables on the `#0B0D10` background), the docs site (favicons + an inline nav/hero `<symbol>`), and both sitrep dashboards (the hosted `deploy/sitrep` Worker via inline `mark`/`favicon` consts in `render.ts`, and the local `.claude/sitrep/sitrep.sh` twin), where the mark replaced the old animated-waveform placeholder in the header and is the favicon. The macOS **menu-bar** item stays the live `WaveformGlyph` (service-health signal), not the static mark.

## Commits, branches, versioning

- Conventional Commits (`feat`, `fix`, `docs`, `refactor`, `perf`, `test`, `chore`, `ci`, `build`). Breaking change: `!` after the type or a `BREAKING CHANGE:` footer.
- Never commit or push directly to `main`. Work on `feat/...` branches merged into the stacked `milestone/phase-N` integration branches; `main` advances only via reviewed `phase-N -> main` PRs (see "How this repo builds itself").
- Do not reference AI tooling, Claude, or automated attribution in commit messages.
- The version lives only in the top-level `VERSION` file. Do not edit it by hand. On merge to `main`, the `Version Bump` workflow reads the PR's `version:major` / `version:minor` / `version:patch` label, bumps `VERSION`, syncs `server/orchestrator/src/orchestrator/__about__.py`, updates `CHANGELOG.md`, and tags. A PR with no `version:*` label merges without a bump. The bump job pushes the bump commit + tag **directly** to `main`, which `main`'s required status checks (`CI gate`, `CLAUDE.md updated`) would otherwise reject, a direct push carries no PR checks. So it authenticates with the `RELEASE_TOKEN` secret (a fine-grained admin PAT, Contents: write); `enforce_admins` is off, so that token bypasses the checks. If releases stop tagging and `VERSION` stalls, check that `RELEASE_TOKEN` exists and is unexpired: without it the push is rejected with "protected branch hook declined".
- Keep `.pre-commit-config.yaml`, the CI jobs in `.github/workflows/`, and the gate commands in `CONTRIBUTING.md` in sync in the same commit when any of them change.
- Per-file AGPL-3.0 headers are enforced two ways (#245): the `license-headers` pre-commit hook runs `scripts/license_headers.py --check` before each commit, and `test_license_headers.py` re-runs the same check in the required Python gate. Stamp new files with `python scripts/license_headers.py --apply`.

### Keep this file current

- **Every PR must update `CLAUDE.md`.** Before a PR is merged it must include a change to this file: at minimum, reconcile the "Current status" / known-gaps section with what the PR changes (a gap closed, a new gap opened, an architecture note that is now wrong), and update any convention or gotcha the PR affects. If the PR genuinely has nothing to record here, that is rare: state why in the PR description and add the marker `[skip claude-md]` to the PR title or body to bypass the gate.
- This is enforced by the **`CLAUDE.md updated`** CI check (`.github/workflows/claude-md-check.yml`), which fails a PR whose diff does not touch `CLAUDE.md` unless the `[skip claude-md]` marker is present. The point is to stop this file from drifting stale the way the status section did; treat it as living documentation, not a one-time write.
- **Autonomous-engine PRs.** The engine updates CLAUDE.md when an issue warrants it (a gap closed or opened, a changed status, convention, or gotcha); see `automation/engine-prompt.txt`. When an issue does not touch CLAUDE.md, `automation/run_engine.sh` appends the `[skip claude-md]` marker automatically so the gate does not stall the engine (a red check leaves the PR unmerged and halts the loop). The engine must not invent trivial edits just to satisfy the gate.

## Gotchas

- **Docker on macOS cannot access the Apple GPU.** This is a Hypervisor.framework limitation, not an Ollama bug, and it shapes the whole deployment. The model engine runs natively (Metal); only the non-GPU services are containerized. On a Mac, containers reach host-native Ollama via `OLLAMA_HOST=http://host.docker.internal:11434`. On Linux + NVIDIA, everything runs in-container with GPU. That is why there are two deploy paths.
- **CI compose stacks must publish no host ports.** The self-hosted Linux runner drives the host Docker daemon over a mounted socket and shares the host network namespace, so a published port is a host-wide lock: two jobs (or one leftover container from a cancelled run) both wanting 8000/8880/8001 fail the bring-up with `port is already allocated`, which reads like a flake but is not. `server/docker-compose.ci.yml` therefore clears the base file's `ports` with `ports: !reset []` and the golden path probes every service from inside the compose network (`$COMPOSE exec -T orchestrator python -`, dialing siblings by service name). Do not reintroduce a `ports:` mapping or a `curl 127.0.0.1:<port>` probe on the runner in any CI compose path.
- **CI runs on self-hosted runners, and two of them are special.** `ci.yml` selects runners by the `CI_RUNNER_LINUX` / `CI_RUNNER_MACOS` label vars; if none are online a PR's jobs queue and look like a hang. Only two checks gate `main`: the aggregate `CI gate` (passes only when every triggered component gate passed or was skipped) and `CLAUDE.md updated`. The `Mac app (Swift)` gate needs a **native macOS** runner (a Linux container has no Xcode/Swift), so it cannot share the Linux runner. And the containerized Linux runner **must** run with `network_mode: host`: the Orchestrator Python gate's `[postgres]` tests hit `localhost:5432` against a `services:` Postgres sibling container, which on the default bridge network is refused (reads like a flake, is not). Both runners and the fix are captured in [`deploy/ci-runners/`](deploy/ci-runners/).
- **The transport is iroh, app-level, not a VPN.** The link runs inside the app over QUIC, dialed by the Mac's public key, so it consumes no Android system VPN slot and needs no TUN device or elevated networking. The user can run any commercial VPN (or none) for general traffic and split-tunnel-exclude the Sotto app to keep the path direct. Anonymizing general internet traffic is a separate, optional concern, not part of the link. Do not reintroduce a system-VPN dependency (no Tailscale, no mandatory exit node); that was an earlier design that iroh replaced.
- **No public attack surface.** Peers authenticate each other directly by public key; there is no hosted control plane brokering keys (you hold them). The only optional infrastructure is a relay used when two peers cannot punch a direct path, and it forwards ciphertext only. The Mac exposes no internet-facing endpoint. Do not add one.
- **Audio is ephemeral.** Transcribe, act, discard. Only the rolling text context is kept. Do not add audio persistence.
- **Closing a QUIC connection discards stream data the peer has not read yet.** That is why the pairing confirm exchange sends a one-byte ack after the decision byte and waits for the peer's ack before closing: without it, whichever sidecar finished first tore the connection down and destroyed its own decision in flight, committing trust on one side only (a ~17% flake the smoke gate surfaced). Any new sidecar-to-sidecar exchange whose last message matters must end the same way, or hand the close to exactly one side. Do not "simplify" that ack away.
- **Tools are opt-in and two-tier.** Only enabled tools are passed to the model as callable function schemas. Disabled tools reach the model as name and one-line description only, never callable. Every tool maps to a real Android permission or Shizuku grant, carries a risk tier, and is off by default. High-risk tools require per-use confirmation. Per-project overrides apply.
- **Models are Gemma 4** (real; released April 2026), served on the mini as the **MLX variants** (`...-mlx`) for Apple Silicon acceleration, behind the orchestrator's Ollama-compatible API (the design's "Ollama then MLX on the hot path"). Quality tier (31B dense) and fast tier (26B MoE) at **Q4**, not q8, so both stay resident alongside the speech stack on the 48GB box; `gemma4:e4b` is the phone's on-device fallback. The exact tags live in config / the `ModelRouter` table (verified in #91), never hardcoded in the loop, so the plain `gemma4:*` strings still shown in `config.py` defaults and the specs are placeholders that the deploy config overrides with the real `-mlx` tags. Do not assume post-cutoff models do not exist; verify tags before changing them.
- **The live sitrep is a Worker, not a Pages route.** https://sitrep.doyled-it.com renders the backlog, engine state, and runner fleet from the GitHub API on every refresh ([`deploy/sitrep/`](deploy/sitrep/)); `.claude/sitrep/sitrep.sh` is the local twin that writes the same dashboard to a file. It cannot live on `sotto.doyled-it.com` because that is Pages and therefore public (see the next gotcha), so it sits behind Cloudflare Access with the GitHub token as a Worker secret, and the Worker verifies the Access JWT itself rather than trusting the route. It fails closed: with `ACCESS_TEAM` or `ACCESS_AUD` unset every request gets a data-free 403. Its milestone buckets mirror `automation/next_issue.py`, so if you change what ready or blocked means there, change it in both. Keep it one subdomain level deep: Cloudflare's free Universal SSL covers `doyled-it.com` and `*.doyled-it.com` but not `sitrep.sotto.doyled-it.com`, which fails the TLS handshake outright (tested), so a deeper name would need paid Advanced Certificate Manager. Two Worker gotchas learned the hard way: the stylesheet is a TS string module (`src/styles.ts`), not a `.css` import, because Wrangler applies no CSS loader and an import silently yields an empty `<style>` (unstyled page); and the per-PR CI dots read the **Actions** API (`/actions/runs?head_sha=`), not the Checks API, because "Checks" is a GitHub-App-only permission a fine-grained PAT cannot hold.
- **Pages is public even though the repo is private.** Anything in `docs/` is world-readable once published. Do not put anything sensitive there.
- `CLAUDE.md` is intentionally tracked in this repo via a `!CLAUDE.md` negation in `.gitignore`, which overrides the global ignore. Keep it that way.
