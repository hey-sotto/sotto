# Android app guide

`app/` is the Sotto phone client (Kotlin, Jetpack Compose, Material 3): the microphone and the
hands. It claims the assistant role, captures and plays audio, and runs tool calls as device
actions. The root `CLAUDE.md` still applies. Code lives under
`app/src/main/java/com/doyledit/sotto/`.

## Conventions

- MVI: a ViewModel exposes one immutable `UiState` as a `StateFlow`; one-shot effects use a
  separate channel. The voice loop is an explicit state machine (Idle, Listening, Transcribe,
  Thinking, Speaking, Executing) whose active states own a coroutine scope, so a barge-in tears it
  down and returns to Idle.
- A client that speaks the data plane reuses `transport/SidecarDataPlane` (`hello` + `tunnel.open`
  handshake, request framing). REST clients go through `chat/SidecarHttpExchange`;
  `TunnelingChatCompletionsClient` still carries its own copy for the SSE path.
- **Every blocking tunnel read closes its socket on cancellation.** A socket read ignores coroutine
  cancellation, so a `withTimeout` (the 15 s chat load, the link probe) bounds nothing unless the
  socket is closed. Open connections with `SidecarConnector.useConnection { }` and wrap any other
  read of a `DuplexStream` in `closeOnCancel { }` (`transport/SidecarConnector.kt`). A new client
  that calls `connector.open().use` directly reintroduces the hang. `DuplexStream.close` is
  idempotent. The production close shuts down the socket's input and output first
  (`closeWakingReaders`), because a bare close of a Unix socket fd does not wake a blocked reader.
  Framed sync and control `receive()` close the stream when cancelled (a half-read frame is
  unusable); a receive that finishes leaves it open. `TunnelingStoreRotationClient` is the one
  deliberate exception: its own watchdog closes the socket on timeout and on cancel.
- REST clients throw `RestHttpException` (status plus error envelope) for a refusal and a plain
  `IllegalStateException` for a transport fault or a reply with no status line. Tell them apart by
  type, never by message.
- Decorators over `ChatCompletionsClient` (alerting, unlocking, fallback, pairing-aware) must
  forward every argument, binding and turn id included. `stream(messages, voice, turnId, binding)`
  is the one abstract method so no implementation can drop the ids.
- Gate: `./gradlew ktlintCheck detekt test`. JVM tests pass on software Keystore keys and fake
  audio, so several traps below only show on a device. Gradle's build cache replays a passed test
  task, so loop a flaky test with `--no-build-cache` (and `cleanTestDebugUnitTest`) or it proves nothing.

## Voice

Voice, wake word, overlay and spoken confirmation: read
`app/app/src/main/java/com/doyledit/sotto/voice/CLAUDE.md` before touching `voice/`, `ui/voice/`,
`assist/`, `WakeWordService.kt`, `WakeWordReArmReceiver.kt`, or the confirmation path.

## Transport, pairing, link status

- An unpaired phone has no dial target: `UnpairedChatCompletionsClient` fails the turn with "pair
  in Settings". Chat clients resolve the peer per turn (`PairingAware*`) because the conversation
  ViewModel outlives the trip to the pairing screen. There is no dev peer and no seeded trust.
- Unpair calls the sidecar's `trust.revoke`, it does not delete `trust.json`: the sidecar holds that
  file in memory and rewrites it whole on the next pairing, which would resurrect the old Mac.
- `ProbingLinkStatusSource` dials a tunnel and calls the peer-exempt `GET /health`
  (`SidecarHealthProbe`). Backoff 2 s to 60 s while offline, no polling while online, `recheck()` on
  demand (a recheck that cuts a wait short does not advance the ladder), 15 s per probe, never for
  an unpaired phone. It probes rather than subscribing because the sidecar's dialer-side
  `peer.connected` / `peer.disconnected` are unbuilt (transport.md 2.6) and the data plane opens a
  tunnel per request, so events would flap the banner.

## Chat and conversation

- **Binding.** `ConversationUiState.binding` (`ChatBinding`: chat id plus project id) rides every
  turn as `X-Sotto-Chat-Id` and `X-Sotto-Project-Id` headers only. Never also as body fields
  (`400 id_conflict`). Send both ids: a chat outside the resolved project is `404 chat_not_found`.
- `StreamEvent.Routed` carries the echoed ids before any SSE event. An unbound conversation adopts them
  at once; a bound one never rebinds on a different echo.
- **New chat is lazy**: it binds to nothing and the first send creates the chat. The Mac auto-titles
  (api.md 7.6); the phone calls `ChatManager.refresh()` once per turn the Mac finished.
- `404 chat_not_found` / `project_not_found` on a bound chat is `chat_gone`: unbind, clear, restore
  the unsent message to the composer (unless a newer draft exists), banner with no Retry
  (`canRetry`), refresh the drawer. **Never resend by itself**: it would carry the dead chat's
  transcript into a new one. A new chat in a gone project gives `PROJECT_GONE_NOTICE`.
- Only the wake overlay's `ConversationViewModel` (`transportFactory(appContext, origin =
  ChatOrigin.WAKE)`) sends `X-Sotto-Origin: wake`. Each wake is a new hidden chat; the session's
  follow-ups share it. The phone still resends its whole transcript as `messages`.

### Drawer, projects, notes

- The drawer lists Pinned, Projects (collapsible), Recents, and "Voice commands" (hidden wake chats:
  Keep, Pin, Delete; reading one never promotes it). Pin on a hidden chat sends one PATCH with
  `pinned: true` and `hidden: false`. Chats are read with `hidden=any`. Projects come from
  `ProjectsRestClient` (only REST marks the default project) through ordered reads that keep the
  last good list on failure.
- A project named exactly `default` (trimmed, case-sensitive) with no instructions that is not
  `is_default` is a leftover copy (`ProjectInfo.isLeftoverDefault`, `shownProjects`). Never show
  it: its chats count as "No project", and a move to "No project" still names the real default's
  id. The phone refuses `default` as a created or renamed name (`isReservedProjectName`).
- Key every drawer row by chat (`key(chat.id)`) and each group by project: menus and dialogs are
  remembered state, and a reordering re-read would leave them on another chat. The drawer takes
  state fields plus a remembered `DrawerActions`, so a streamed reply does not recompose it.
- A failed drawer action is `ConversationUiState.actionError`, separate from the turn `error`; its
  Retry reruns the action (`ChatActionFailures`). It shows in the drawer while open or opening, in
  the conversation once closed, never both.
- Project screen (`Route.Project`, `ProjectViewModel`): only a Mac that answered can say a project is
  gone. An unpaired phone (`MacNotPairedException`) or unreachable Mac shows a message and stays.
  "Project gone" means a `404` whose envelope `code` is `not_found` with `param` `project_id` or a
  message starting "unknown project" (`RestHttpException.isUnknownProject`). An older Mac's generic
  404 has a null `code`, so key on the code, never the type. The screen reaches the conversation
  through a `ConversationHandoff` (one per nav host, never global).

## Model picker

- `ModelPickerBadge` shows the tag the Mac confirmed or last served. The sheet opens fully expanded
  and pads above the navigation bar (Material 3 draws it edge to edge, so the download field sat
  under the system buttons). A switch is not optimistic: the badge moves when the Mac confirms.
- Open gap: a model pull is collected in the picker's `viewModelScope`, so a killed process drops it
  with no completion notification (a foreground service is the fix).

## Tools

- `ToolLoopService` (foreground) runs `ToolLoopController`: opens `sotto/ctrl/1` to the paired Mac
  (via `MacPeerStore`), reconnects, pumps `tool.invoke` frames through one `ToolInvocationHandler`,
  sends the opening `caps.report`, and writes results back.
  It declares `foregroundServiceType="specialUse"` (manifest and `startForeground`, API 34+ guard)
  with the `PROPERTY_SPECIAL_USE_FGS_SUBTYPE` explanation, not `dataSync`: the app targets SDK 36, so
  Android 15 caps `dataSync` at about 6 hours per 24. If the platform still calls `onTimeout` (both
  signatures), `ToolLinkTimeout` cancels both loops, raises the standing `SottoAlert.LinkPaused`
  (`AlertSlot.LINK_PAUSED`) once, and stops the service; `LinkLossWatcher` resolves it when the control
  stream next opens. The only restart points are `MainActivity.onStart` (every visible start, not just a cold create) and pairing; the service also clears the notice on create. Do not move it back
  to `dataSync`; `ToolLoopManifestTest` pins the types (`WakeWordService` stays `microphone`).
- The Tools screen renders the Mac's `GET /v1/tools` catalog (`ToolCatalogClient`,
  `ToolsListViewModel`) grouped by risk, cached in a DataStore (`ToolCatalogSource`) so it renders
  offline, and refetched once per drained sync session (`CatalogRefreshingListener`). The permission
  requested on enable comes from the catalog's `capability` key.
- Toggles persist in a DataStore-backed `ToolPolicyStore` (the loop's veto and the Tools screen share
  one instance), each with its own `updated_at` and `confirm`. They sync both ways as `tool_toggle`
  records (sync.md 7.4): after each drain the phone seeds every stored toggle that beats the mirror's
  `tool:global:*` record and applies a mirror record that beats the store. Every reconcile runs under
  the store's policy lock with a compare-and-set, so a tap is never undone by a sync. The first sync
  is the union of both sides ("on if on anywhere").
- DataStore must stay at 1.3.0 or newer. In 1.1.x and 1.2.x a `data` collector could stay on a stale
  value for good when an edit landed during its first read, which froze `ToolPolicyStore.toggles` and
  the synchronous `isEnabled` veto. `ToolPolicyStoreTest.editsDuringStartupAlwaysReachTheSnapshot`
  pins it (reliably red on 1.1.1), so a version revert fails the gate.
- Erase records an explicit off for every stored toggle and cached catalog tool and keeps them until
  they sync to the next paired Mac (it unpairs first), so that Mac's older "on" rows cannot re-enable
  wiped tools.
- Open gaps: `app_control` and `set_location_mode` (Shizuku) have no executor and the probe still
  reports them granted, so an enabled one resolves `unavailable` at dispatch. The Mac's compose-time
  caps gate has no live caller yet (exposure is policy-only).
- **No phone number reaches the Mac from the phone.** A resolved number lives only in the arguments
  the phone executes, the confirmation, and the card.

### Contacts resolution

- `ContactResolver` (over `ContactsContract` behind a `ContactSource` seam) resolves `to` for
  `send_sms` and `place_call` on the phone. A number-shaped input is used as is (no contacts access
  needed). A name matches exactly, then a number label the owner was just offered (`Mom (mobile)`),
  then whole leading words, ignoring case, accents, punctuation, emoji. The first tier with a hit
  wins. The words tier is whole words only ("dan" does not find "Daniela") and a one-letter word
  never matches, so a short prefix cannot text the wrong person or enumerate the address book.
- No match is `bad_arguments`. More than one number is the `ambiguous` error, listing choices by
  label only, never a number (over 5 matches says "too many" and names nobody). `PhoneNumberMask`
  masks numbers typed into display names or echoed by platform errors to `[number]`.
- Resolution runs in `DeviceToolExecutor.prepare`, before the confirmation card, so an ambiguous or
  unknown name is refused with no card and `ConfirmationRequest.recipient` names the real number.

## Sync mirror (phone half, sync.md)

- `sync/` holds the framing, change-record codec, `SyncMirror` (LWW apply, atomic batch-plus-cursor,
  dirty tracking, dead letters, buffered full-resync swap), `SyncSession` (hello, drain, push, live),
  and the `SyncEngine` reconnect loop run by `ToolLoopService`. `SyncProjectsClient` and
  `SyncToolPolicyWriteThrough` read and write the mirror.
- `SyncProjectsClient.history` is always empty: a transcript belongs to one chat and comes from
  `ChatManager.select`, never from a merge of a bucket's chats. A launch is unbound and shows an
  empty conversation. Do not rebuild a bucket transcript from mirror messages.
- Push rules: chunks of at most 500 changes, the next chunk only after the previous `push_ack`, accept
  only the ack for the push in flight, and a `stale` winner moves the cursor only when its seq is
  `cursor + 1` (sync.md 5.6), so it never jumps past a live change in flight.
- Open gap: the mirror is in-memory and backfills from `cursor = 0` each launch (a Room mirror is a
  drop-in behind `SyncMirror`).

## Off-network text

- A paired phone whose Mac turn produces no content (dial failure, dropped stream, transport throw)
  reroutes that turn to Gemma 4 E4B on the phone via MediaPipe LLM Inference (`tasks-genai`, behind
  the one-method `OnDeviceLlm` seam). `GemmaPrompt` renders the turn template and trims context on
  the phone; the orchestrator does not serve this model and prompt notes never reach it.
- **A turn that already streamed content is never rerouted** (it would splice two models' answers).
  An unpaired phone gets the pairing prompt instead.
- Open gaps: the `.task` bundle is sideloaded into `files/models/` (`EdgeModel`, #226); the fallback has
  no tools or memory.

## Onboarding, settings, notifications

- Onboarding (`ui/onboarding/`): welcome, microphone, `POST_NOTIFICATIONS` (dropped below Android
  13), notification-listener access, optional Shizuku, optional store-key restore, then pairing.
  Every grant step is skippable. `OnboardingViewModel` is a JVM state machine with OS reads behind
  `OnboardingGrantProbe` / `ShizukuGrantRequest` / `OnboardingCompletion`. Completion is one
  SharedPreferences boolean (`OnboardingCompletionStore`), read synchronously because it picks the
  `SottoNavHost` start destination. The step rides a `SavedStateHandle` so the two steps that leave
  the app survive process death.
- **The store-key restore step sits before pairing on purpose.** Once paired, the deliverer hands a
  locked Mac whatever key the phone holds (minting one if none), so a returning user who paired first
  would mint a new key and the Mac would refuse it as a mismatch (recoverable by restoring).
- Erase (`LocalDataEraser`) empties the live tool-policy and sync stores through their own APIs
  (deleting a DataStore file under a process singleton leaves every enabled tool callable), clears
  every file in `LocalDataEraser.PREFERENCE_FILES` (pinned by a test), deletes `voiceprint.enc`, the
  store-key blob and `diagnostics.jsonl`, and keeps `tool_policy.preferences_pb` (the offs must survive a process death).
  It spares `sidecar/node.key` and the model bundle.
- Notifications (`notify/`: two channels, `AlertCenter`, `AndroidNotifier`). Rules before adding an
  alert source: nothing posts while the app is on screen; a standing alert (`SottoAlert.standing`)
  suppressed in the foreground is deferred, not dropped, and a transient one is forgotten; one row
  per `AlertSlot`, so a reconnect ladder cannot buzz the phone; a source resolves its own alert when
  it stops being true. A finished reply notifies nothing, do not add it back.
- Sources are decorators over existing seams: `AlertingChatCompletionsClient`, `AlertingToolExecutor`,
  `ToolConfirmationController`, and `LinkLossWatcher` (five consecutive failed dials; an open dial also resolves `LINK_PAUSED`).
  `AlertCenter` holds its lock across the `Notifier` call on purpose: posting outside it let a resolve
  overtake the post it should follow and cancel a live alert.

## Diagnostics log (`diagnostics/`)

- A local, bounded, content-free log of link events, wake scores and turn timing: at most 7 days and
  5,000 events (`FileDiagnosticsLog`), JSON lines in `diagnostics.jsonl`, batched off the caller's
  thread (5 s or 50 events, and on activity stop). It never leaves the phone (no network, header,
  sync record or notification text). On by default; the switch pauses and does not clear.
- **The schema is closed.** Events hold numbers, booleans and enums only. A String property fails
  `DiagnosticsSchemaTest`; never add one, and map failures to `LinkFailure`, never to a message. No
  transcripts, contact data, chat, turn or project ids, or the Mac's address.
- Link events: one `LinkEventCollapser` per plane (PROBE in `ProbingLinkStatusSource`, CONTROL in
  `ToolLoopController`, SYNC in `SyncEngine`, DATA in `SidecarHttpExchange` and the chat SSE stream in
  `TunnelingChatCompletionsClient`) folds identical consecutive failures into one event with
  `repeats`, written when the streak ends, every 5 minutes of a continuing one, and on activity stop
  (`LinkEventCollapser.flushAll`). `LinkFailureMapper` reads the exception type, HTTP status and the
  sidecar's fixed `error.code` (`SidecarErrorCode`), never a message. Unpaired dials are `NOT_PAIRED`;
  `SIDECAR_DOWN` means an internal fault or no code; a refused tunnel maps from its code
  (`dial_timeout` is `TIMEOUT`, `dial_failed` is `REFUSED`). A stream that opened then ended is
  `DROPPED` with its lifetime, except an erase pause or a cancel. A rate-limited ok (CONTROL and SYNC
  30 s, DATA 1 min) leaves a failure streak running, so an open-then-drop loop is one line. A 5xx is
  a failure, any other answer is ok. REST and SSE clients are built per call, so they share
  `LinkEventCollapser.dataPlane(context)`.
- PROBE failures are `TIMEOUT` or `OTHER` ("not reachable"); CONTROL and SYNC carry the types.
- Turn timing: one `TurnTimer` per `ConversationViewModel` (`viewModel.turnTimer`), one `TurnEvent` per
  turn. `begin` is the owner's invocation (a typed send or retry in the ViewModel; the voice loop at
  mic start or hold), `finish` is the reply end or failure (ViewModel: `Done`, `Failed`, a dead
  stream). A cancelled stream still ends the turn: the chat or project switch and `onCleared` call
  `abandon` (not ok, no failure class) before the cancel (never from the cancelled coroutine, which
  unwinds after the next `begin`), so stamps never leak into the next turn and a dismissed overlay
  still logs its turn (an unsent voice turn is left to `discardUnsent`, never logged as a failure). A
  stream's marks and finish carry the turn `serial` it started under (`markFor`, `finishFor`), so a
  reply streaming at a push-to-talk barge-in cannot write to the next turn. Stage stamps use the monotonic clock
  (`SystemClock.elapsedRealtime`), the wall clock only stamps `atMillis`. A successful voice turn is
  held after `finish` until first audio or `settle()`, because a short reply can finish streaming
  before it is spoken. `ON_DEVICE` only when `ServedLocally` arrived; failures come from
  `LinkFailureMapper.fromTurnFailure` (a fixed code lookup, never the message). The timer holds stamps
  and a mode only: never pass text, ids or names into it. `mark` and `finish` are cheap and
  non-suspending, so the audio callback may call them.
- Wake events come from `WakeWordListener` (see the voice guide). `record` never blocks or throws;
  call it freely from the audio and dial paths. `clear` and the flush share one mutex, so a flush
  cannot re-create an erased file. `clear` does its file work on `ioDispatcher` (default
  `Dispatchers.IO`) because the screen and the eraser call it from the main thread (a test pins the
  hop). The whole clear is non-cancellable (no suspension point between the file delete and
  the memory wipe). It drops pending producer state by generation, never by timestamp (a clock step
  must not black out recording): it discards its collapsers' streaks, and a producer holding an event
  across a clear (`TurnTimer`, the wake listener's held miss) reads `clears` when it starts and writes
  with `recordUnlessCleared`. A new producer that holds state must do the same.
- Screen (`ui/diagnostics/`, Settings -> Diagnostics, `Route.Diagnostics`): one `LazyColumn`, so a
  200 percent font scale never clips; buttons are stacked, rows have no line cap. It draws the
  newest 200 rows (`MAX_ROWS`) and says how many more exist; Export carries everything. It re-reads
  on resume (no change feed). Row keys are `atMillis` plus a counter. The first turn stage is "Mic
  open delay" (the overlay stamps WAKE after the mic is up), never "wake to mic". The privacy line names what is not stored (audio, words, contact names, phone
  numbers), never "no numbers": events hold durations and scores.
- Export: `CreateDocument("text/plain")`, `sotto-diagnostics.txt`, no permission. The ViewModel holds
  the text until the picker answers (never `rememberSaveable`: 5,000 lines overrun the saved-state
  limit) and rebuilds it after process death. A backed-out picker reports nothing; `exporting`
  ignores a second tap. The write runs on `Dispatchers.IO`.
- Words: `DiagnosticsWords` feeds the rows and `SpokenText.Diagnostics` (screen and TalkBack agree);
  each row and the summary are one `readsAs` node; clear is confirmed.
- Erase wiring: `diagnostics.jsonl` is in `ERASABLE_FILES`, `diagnostics_prefs` in `PREFERENCE_FILES`
  and the process log in the eraser's live stores (pinned by a test). A new file joins them.

## Accessibility

- TalkBack wording is pinned in `ui/a11y/SpokenText.kt` (pure, unit-tested), not left to layout
  concatenation. Attachment points are in `ui/a11y/Semantics.kt` (`readsAs`, `decorative`,
  `sottoHeading`, `announces`, `traversalGroup`).
- A `contentDescription` on a non-merging container with children is never spoken (the node is not
  focusable). Put it on a leaf or a merged node (a markdown reply is grouped, not described).
- A live region whose description changes every frame (mic level, progress percentage) traps a
  reader on a node that re-announces forever. Make fast-changing visuals `decorative()` and announce
  status once from adjacent text. A real TalkBack pass is `test:manual`.

## Store key (`storekey/`)

The phone is the sole durable custodian of the 32-byte key that unlocks the Mac's encrypted store.

- `KeyVault` holds the key in a Keystore-KEK-wrapped, generate-once blob (plain-file fallback where
  the Keystore is unusable). It fails loud rather than regenerating an unreadable key, which would
  orphan the Mac's ciphertext. `DeferredKeyVault` defers the build-time round-trip proof to the first
  key operation, off the main thread.
- `StoreKeyDeliverer` delivers the key only when the Mac reports `orchestrator_locked`
  (`TunnelingStoreUnlockClient`). It detects locked first because `/v1/unlock` bumps the sync epoch
  every call, and a mutex serializes callers so the on-connect trigger and a turn cannot double-bump.
  `UnlockingChatCompletionsClient` retries a turn that hit `orchestrator_locked`.
- **Key mismatch.** `StoreUnlockClient.unlock` returns `UnlockResult` (`Unlocked`, `KeyMismatch`,
  `Failed`). Only a `409` whose `error.code` is `key_mismatch` is a mismatch; any other 409 is a
  plain failure. The deliverer then holds the refusal for the Mac (node id) and key (SHA-256 digest,
  in memory, never logged) that were refused: `ensureUnlocked` returns `Outcome.KeyMismatch` without
  probing or sending, so a wrong key is not re-offered on every poll. A different Mac or key never
  inherits the hold, and a 409 that lands after the Mac or key changed, or after any clear (a
  generation check under one lock), is not held. The hold check reads with `KeyVault.peekStoreKey`,
  which never creates a key, so the mismatch path cannot write to an erased vault.
  `redeliver()` (Retry, restore), `forgetMismatch()` (unpair, erase) and `revalidate()` (Settings
  resume, so a re-pair is noticed) clear it. `StoreKeyDelivery.forContext` is the one process-wide
  deliverer, shared by the conversation and Settings.
- `UnlockingChatCompletionsClient` fails a turn with `KEY_MISMATCH_MESSAGE` on `Outcome.KeyMismatch`
  (keeping the locked code). Settings' Store key section shows the same message, a Retry with
  visible status (message kept up while sending; a result is dropped when a restore, re-pair, erase or
  another delivery changes the state, and a Retry still running then does not write its result back),
  and hides a "Restored" notice while the mismatch still stands. Onboarding's restore
  does not clear the hold (nothing is paired there); the keyed hold covers any other install path.
- **Build any new Keystore-backed blob on `AndroidKeystoreKek.provenWrapper`**, which always sets
  `setRandomizedEncryptionRequired(false)`. The default randomized-IV mode refuses the
  caller-supplied nonce `AesGcmKeyWrapper` passes (`CALLER_NONCE_PROHIBITED`), so every wrap threw on
  a device while JVM tests on a software key passed. A JVM test cannot catch the flag's absence.
- `selectStoreKeyWrapper`: replace a stale KEK only when no wrapped blob exists (a refusing KEK can
  never have sealed one); with a blob present, keep its KEK. A bare 32-byte blob is the old plaintext
  fallback, read as the key and rewrapped by the next install.
- **A Keystore failure with a wrapped blob on disk fails closed (`RefusingKeyWrapper`)**, never
  falling back to the plaintext wrapper, or a restore would overwrite the wrapped blob with the key
  unencrypted. `DeferredKeyVault` rebuilds a refusing vault before every key operation (it never
  writes), so a recovered Keystore or erased blob clears it without a process restart. A working
  vault, which owns the blob's mutex, is never rebuilt.
- Backup: Settings -> "Store key" seals the key into a one-line passphrase envelope
  (`Pbkdf2GcmEnvelope`: PBKDF2-HMAC-SHA256 at 600k rounds, AES-256-GCM, salt and work factor bound as
  associated data and range-checked before derivation, so a hostile file cannot cheapen or stall it)
  via the Storage Access Framework. Restore uses `KeyVault.install` (32 bytes only, atomic, under the
  vault mutex). `KeyBackupController` owns the rules; Settings and onboarding each hold one privately.
  Passphrase fields carry autofill content types, and backing out cancels the autofill session so an
  abandoned passphrase is never offered for saving.
- Both vaults share `writeAtomically`: seal first, then `fsync` the temp file before the rename. A
  power cut can otherwise leave a zero-length blob in place of the only copy of the key.
- A restored key reaches a Mac only while it is locked (the deliverer never sends to an unlocked
  Mac); Settings offers it right after a restore.
- **Rotation (#468, `KeyRotationController`, `StoreRotationClient`).** `KeyVault` keeps a PENDING
  slot (`store-key.enc.pending`, sealed like the active blob): `beginRotation` (refused with no
  active key or one already pending), `promotePending` (one same-directory rename, so a crash leaves
  old-active plus pending or new-active alone), `discardPending`. The active key is never rewritten
  before the Mac answers `200 {"status":"rotated"}` on `POST /v1/rotate-key`. The controller runs it
  in its own process-lifetime scope (`startRotation`; the ViewModel only observes, so leaving
  Settings never drops the Mac's answer), under `StoreKeyDeliverer.exclusive`, and refuses unless
  paired, Ready (15 s probe deadline) and no #372 hold. Pending is discarded ONLY on a (status, code)
  pair the contract calls nothing-changed (`400 invalid_key`; `409 encryption_disabled`,
  `key_mismatch`, `rotation_in_progress`; `503 orchestrator_locked`, `busy_retry`; `500
  rotation_failed`) or a request that never left (`NotSent`). Everything else (unknown code, cut-off
  or non-JSON body, 502, other 4xx or 5xx, a 2xx without the body) is `Unknown`: the Mac may have
  committed, so pending is kept. The client reads for up to 65 s; its watchdog closes the socket on a
  timeout AND on a cancel, because a blocking read ignores coroutine cancel and would hold the lock.
- **Settling an unresolved rotation.** A pending key is settled by (a) the deliverer offering it ONCE
  when the Mac answers the active key `key_mismatch` (accepted: promote; refused: discard, hold the
  ordinary mismatch), and (b) `settlePending()` on Settings resume and link-online, which probes a
  Mac that stayed Ready with `client.probe(pending)` (`confirm` with `probe: true`; the Mac checks the
  key against its live one and deletes nothing): `verified` promotes with the confirm owed (sent only
  after the backup, below), `key_mismatch` discards, else it stays unresolved and no new rotation
  runs. Settling never sends the deleting confirm. Pending is scoped to the Mac it was made for
  (`RotationStateStore.pendingPeer`): another Mac neither gets it offered nor discards it.
- **Promotion** (both sites) runs in `NonCancellable`, and writes both owed flags with a flushed
  `commit()` (`PreferenceBackend.putBooleanNow`) BEFORE the rename: a kill then leaves at worst a
  needless nag, never a lost backup obligation. A promote that fails after the Mac's 200 is
  `PromoteFailed` (pending kept, honest text), never "nothing was changed".
- **Backup and confirm.** After promotion the Settings flow opens the backup export. The Mac is told to
  delete its old-key copy (`POST /v1/rotate-key/confirm`, new key) only once `backupOwed` is false
  (`confirmMayBeSent`, one line): the copy is the only data the owner's existing backup can open.
  Retried 2 s, 5 s, 15 s on transport failure or `rotation_in_progress` (the status shows
  `finishing`), and again on link-online while `confirmOwed`, but only to the Mac that rotated
  (`RotationStateStore.owedPeer`, set from `pendingPeer` by `owePromotion`; another Mac leaves the
  obligation in place). Any other answer ends it. `backupOwed` clears only on a written backup file
  whose key digest equals the active key's (`backupDone`). Export is off while a rotation is in flight
  or unresolved. Restore, Erase and Unpair are off only while one is in flight
  (`RotationStatus.destructiveBlocked`), never while unresolved or finishing, so a Mac that never
  answers cannot trap the owner. Erase and Unpair run under `exclusive` (they wait for a promotion or
  settle), and the eraser deletes the blobs under the vault's file mutex. The erase dialog adds a
  sentence when a rotation is unresolved (the Mac may already use a new key that the erase loses),
  and the restore prompt adds one while `backupOwed` (restoring over the only copy of the new key).
  The controller reads the pending slot when it is built, and again before the 15 s settle
  (`SettingsViewModel.refresh()` calls `rotation.refresh()` first), so `unresolved` is set before a slow probe. A vault
  fault reading the slot counts as unresolved (`keyStoreUnreadable`: export off, nothing probed or
  sent), never as "no pending key". The `UNRESOLVED` note is true while unpaired too.
  The backup prompt: the "Back up new key" button and note stay until `backupDone`; the export dialog
  opens at most once per Settings visit (`owedBackupOffered`), only while `backupOwed`, and through
  `startExport()` like the button (never mid-rotation or while unresolved). The `Rotated`
  line says "backed up" once nothing is owed (`backupLine`). `selectStoreKeyWrapper` counts a wrapped
  pending blob as sealed, so a KEK reset can never orphan it.
- A chat turn answered `503 rotation_in_progress` shows `ROTATION_MESSAGE`. Erase deletes the pending
  blob and every owed flag and peer; unpair keeps the pending key (it may be the only record of a key
  the Mac committed).
- A new rotation is refused (button off via `RotationStatus.rotateAllowed`) while `backupOwed`
  (`RotationOutcome.BackupOwed`, "back up the new key") or `confirmOwed` (`RotationOutcome.ConfirmOwed`,
  "your Mac has not dropped its copy yet"): the Mac replaces its old-key copy on the next rotate, and
  that copy is the only data the owner's backup can still open. A `confirmOwed` owed to a Mac that is
  no longer the paired one (`owedPeer != peerId()`) does not refuse (`confirmHolds()`), so a re-pair
  never traps the owner; `backupOwed` refuses whichever Mac is paired. Multi-phone: a second phone keeps the old
  key after the first rotates and fails closed with `key_mismatch` until it restores from the first
  phone's backup.
- Open gap: a recovery phrase instead of a file.

## Keeping this file current

Edit this file in the same PR as the code it describes. Replace stale lines rather than appending
new ones. Record current behavior and traps, not history, and keep the file under 400 lines. Put
interface detail in `docs/specs/` and link to it. Orchestrator, sidecar, and mac-app detail belongs
in their own component guides.
