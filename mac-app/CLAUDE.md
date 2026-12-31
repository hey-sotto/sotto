# Mac app guide

`mac-app/` is the SwiftPM package (no Xcode project) behind the sotto Dock app: a three-column
workspace window plus a menu-bar companion that supervises the native services. The root
`CLAUDE.md` still applies.

Gate: `cd mac-app && swiftformat --lint . && swiftlint && swift test`. The Swift gate needs a
native macOS runner (no Xcode on Linux). CI runs it on hosted Intel macOS, much slower than Apple
silicon, so keep each result-builder body small: a toolbar switch over every section that took
0.9 s here failed there as "unable to type-check this expression in reasonable time". Find slow
bodies with `swift build -Xswiftc -Xfrontend -Xswiftc -warn-long-function-bodies=100`.

## Layout

- `Sources/OrchestratorClient`: HTTP/SSE client for the orchestrator (REST and completions).
- `Sources/SottoWorkspace`: the panes (Chats, Projects, Memory, Models, Services, Devices,
  Settings), each as a `*Service` seam, a `*Model`, and views. First run is `OnboardingModel`.
- `Sources/Supervisor`: `Supervisor`, `ServiceSpec`, `LaunchdServiceRunner`, readiness checks, telemetry, `LockController`.
- `Sources/TransportClient`: sidecar control-socket client (pairing, trust, identity).
- Pair window (`Sources/Pairing`): `PairingState.confirming` is the waiting phase ("Confirmed on this device. ...")
  while `driver.confirm(match: true)` is in flight. It has no Cancel: `pair.cancel` after `pair.confirm` retracts nothing (both sides still commit if the peer
  confirms), so `PairingModel.cancel()` is inert then and Esc and window close do nothing. A "no"
  (`reject()`) settles on `cancelled` at once; the `match: false` call finishes in the background,
  writing no state, so `begin()` works again. A peer window end arrives as `pairing_mismatch` (also a
  "no"); `bad_params` means our own window ended. Every failure shows a fixed line (raw text is
  logged), "may or may not have finished" after a sent confirm. VoiceOver hears the waiting line once
  on appear (no live-region trait); coral is for failed only.
- `Sources/SottoMenuBar`: the menu-bar app, `AppDelegate`, panic hot key. `Sources/SottoDesign`:
  tokens, fonts, shared components. `Sources/Updater`, `Sources/Packaging`, `Sources/sotto-package`:
  self-update and the release-side CLI.
- Every dependency sits behind a seam (`HTTPTransport`, `ChatsService`, `ProjectsService`,
  `DevicesService`, `ServiceRunner`, `ProcessSampler`, `ModelDownloading`), so the unit gate needs
  no orchestrator, sidecar, or network. Keep new code behind a seam too.

## Transport to the orchestrator

- The app reaches the orchestrator on **loopback**, never through the `sotto/data/1` ALPN. The Mac
  sidecar listens and its `tunnel.open` is dialer-only (transport.md 2.6); that ALPN is the phone's.
- It still takes its identity from the transport: `SidecarPeerIdentity` reads the Mac's own
  EndpointId from the sidecar for the `X-Sotto-Peer` header. This keeps the orchestrator's
  fail-closed peer check armed. Do not switch it off with `SOTTO_ALLOW_MISSING_PEER`.
- Build `OrchestratorClient`s from the configured orchestrator port, never the loopback constant.
- `stream(_:)` decodes SSE into `routing`/`role`/`delta`/`finished`/`usage`/`artifact` events. A
  stream that ends without `[DONE]` is a failed turn.

## Chats

- A turn adopts the `chat_id` **and** the `project_id` the server echoes in the opening `routing`
  event and sends both on the next turn. Sending only the chat id gives a `404 chat_not_found`
  for any chat outside the default project (api.md 7.3) and brings back orphan chats.
- A turn is guarded by a token checked per event, so Stop or a chat switch cannot let a buffered
  delta write into the conversation now on screen. Keep that check on any new event path.
- The list is one `GET /v1/chats?hidden=any` plus the project list, built once per change into
  `ChatListSections` (Pinned, Recents, collapsed "Voice commands (N)"). Do not rebuild it in a
  view body: the pane redraws on every streamed token.
- "In a real project" is keyed on known, shown projects (`Project.isShownAsProject`), so a chat
  whose project is not read yet stays in Recents instead of vanishing.
- Leftover copies of the default project (`Project+NoProject.swift`: named exactly `default`,
  trimmed and case-sensitive, no instructions, `is_default` false) are "No project" everywhere:
  never shown as a project, never in the move menu or Memory scope pickers. The server data is
  untouched. The Projects pane refuses to create or rename a project to `default`.
- A move always names a project id. "No project" names the real default project
  (`Project.isDefault`). With none known, re-read projects; if still none, error, never send a null project.
- `load()` auto-opens the newest listed chat, never a hidden one. Opening a hidden chat sends no
  `PATCH`; only Keep (`"hidden": false`) promotes. Pin on a hidden chat sends `pinned: true` and
  `hidden: false` in one patch, since a pin on a hidden chat shows nowhere.
- `OrchestratorClient.updateChat` hand-encodes a presence body (`ChatUpdateBody`) and reads the
  chat instead of sending `{}` when nothing changed, because an older brain reads `{}` as a
  title clear. `renameChat` always sends the `title` key (a clear is `"title": null`).
- Selecting a chat fires `POST /v1/chats/{id}/warm` (failures only logged). `requestReveal(chatID:)`
  lets other panes open a chat; `load()` consumes it whether or not it can honor it, so it never
  fires on a later load, and never interrupts the open chat.
- The Chats pane reads projects only on load and when a move needs an unknown default, never after
  a turn; a failed read keeps the last good list. Organization fields decode with defaults when
  absent, so an older brain still lists.
- Open gap: no project filter or model picker in Chats.

## Projects

- **`PATCH` keys on presence, not nullness.** Omitted keeps the value, present replaces it,
  present `null` clears it. Swift carries the three states in `ProjectEdit` / `FieldEdit` and
  hand-encodes the body, because a synthesized `Encodable` cannot tell omit from null.
- `tool_overrides` is a replacement, not a merge. That is the only way to remove an override.
- `DELETE` cascades to chats, messages, scoped `tool_policy` rows, and project memories (sync.md 9.1).
- Project tool overrides are `tool_policy` rows. A phone tool's picker offers only Default and Off
  (a project `true` gets `422 invalid_tool_policy`), a stored `true` reads as Default, and Default
  names its resolved value ("Default (on)") from the global `GET /v1/tools/policy` `effective`.
- `setOverride` is refused when the tool catalog could not be read (the endpoint replaces the
  whole map). It drops a stale phone-tool `true` and any key the catalog lacks before sending.
- The pane lists no default project and tags each chat Shared or Private.
- Project notes (`ProjectNotesSection`): the meter is the server's `tokens_used` / `token_cap`,
  notes group by source chat as the phone does (`groupNotes`: newest group first, newest note
  first). `NoteRowMetrics` centers the dot on the first line.
- The note edit sheet stays open until the write lands, shows the error otherwise, and refuses
  more than 500 code points counted the server's way (whitespace runs collapsed).
- A notes `404` with code `not_found` means the project is gone: reload the project list. A
  `404` without it is a brain that lacks the route: show the "older brain" notice. A note edit or
  delete `404` re-reads the notes and keeps the error. Any other failure leaves the list alone.
- A note group's chat title, and each project chat row, open that chat through `ProjectsPane(onOpenChat:)`.

## Memory

- Runs on `/v1/memories` (memory.md 7). Scope moves as one `MemoryScopeAssignment` (`global` or
  `project(id)`), never two independent fields: the store reads a lone `project_id: null` as
  "unchanged", so a two-step move can strand a row in an invalid pairing.
- "Unsaved" is measured against the last text seeded from the store, not the current row, or a phone
  edit makes an untouched draft look typed-in and Save overwrites the newer edit with stale text.
- The pane shows a memory whose project is gone (the delete cascade is not atomic across both stores). Scope pickers omit the default project and its leftovers (`MemoriesModel.scopeProjects`).

## Models

- Leads with "sotto is using <tag>". Rows: recommended first (with `Download` when absent), then
  the active model when not installed, then installed models. Verdict text comes from the server.
- Nothing is optimistic: the server pins before it persists, so a rejected tag must not look
  active here. Residency is re-read after a switch, not inferred.
- A pull is finished only on the backend's terminal `success` line. A stream that simply stops
  left a partial model. The client tolerates a bare `{"error": ...}` line with no `status`
  (Ollama's mid-stream failure, forwarded verbatim).
- The header follows the model that answered: the stream emits `.served`, Chats reports it to
  `ServedModels`, and Models applies it and drops any catalog read started before it. A failed
  switch re-reads the catalog rather than trusting the error.
- Scorecards read `server/orchestrator/eval/baselines/<suite_version>/`, bundled by `package.sh`.
  `PackagedBaselines` marks nothing recommended; only the server's `recommended` is badged.

## Devices

- Control plane, not data plane: the trust store lives in the sidecar, so `SidecarDevicesService`
  rides the local NDJSON socket (`TrustDriver`), not `OrchestratorClient`. It uses `trust.list`,
  `trust.rename`, and `trust.revoke` (transport.md 5.5) and shows the `torn_down` count.
- Not optimistic: re-read after a rename or revoke (that file is the allowlist). Open gap: no pane polls, so a change made elsewhere shows at the next refresh.

## Settings and first run

- `SettingsPane` renders in the workspace and in the Cmd-, scene from one model, so they cannot
  drift. Edit only knobs with a published contract in config-and-secrets.md section 4: a field no
  service reads is a switch that silently does nothing. No model-tag field (Models owns it).
- **Empty means unset**: an empty relay leaves the variable out of the spec. Values reach the fleet
  via `ServiceConfiguration`, `ServiceSpec.defaults` and `Supervisor.reconfigure(specs:)` at the next
  start; `decodeIfPresent` keeps old configs loading.
- `SOTTO_SIDECAR_BACKEND` must track the orchestrator port, or peer streams hit a closed port while
  every local health check reads green.
- Tool toggles write through to `PUT /v1/tools/policy`, then re-read `GET /v1/tools/policy`, so the
  pane shows the store, not an echo. A `404` shows "the brain is older than this app", not all-off.
  The note follows the catalog's `unavailable_reason`, on or off: "needs a SearXNG URL", or once
  saved "saved, restart the orchestrator in Services to turn it on". Overrides show it too.
- `SettingsModel.detectSearxng` (launch, Settings open) fills `searxngURL` only while the saved and
  typed URLs are empty, rechecked after the probe (a real search SearXNG forwards upstream); callers
  share one probe. It saves just that field and reconfigures (an empty setting drops a hand-added
  env var at the next plist write), never reading the tool catalog (the pane does after it returns).
  `takeSearxngAnnouncement` yields the notice (shown only while the field holds it) once per
  saving detection. A found URL reaches a service only after Start or Restart rewrites its plist
  (agents written earlier keep the old environment). Never installs SearXNG.
- First run is a sheet (`welcome, dependencies, model, launch, pairing, ready`) whose dependency
  check resolves helpers with `ExecutableLocator`, the runner's own trusted-directory rule (bundle,
  Homebrew, system directories, `/Applications/Ollama.app/Contents/Resources`). Unreachable engine is
  `unknown`. Only a missing dependency blocks Continue; `blocking` skips `.model` (the next step
  downloads). Web search is a last optional row (`DependencyID.isOptional`): not in `blocking`,
  ignored by `isSatisfied`, amber when missing, satisfied unprobed while a URL is saved
  (`NativeSearxngProbe` runs only while empty); its remedy links the public setup steps.
- **Model step** (`ModelChoiceModel`, `ModelStepView`). The recommended tag is `recommended` in the
  bundled `comparison.json`, read by the server's rule (`ModelRecommendation`): the one suite
  `package.sh` names in `EvalData/suite_version` (the only suite when there is no marker, none when
  two, none when the marker is empty or names a missing suite: the server's built-in default is
  never named in Swift), a file with both `recommended` and `rows`, a bare name spelled `:latest` (`ModelTag`). No tag
  is named in Swift, tests (use `fake-model:1b`) or docs, and a dev build has none, so the step lists
  what is pulled and preselects nothing. It reads the engine's own `GET /api/tags` (the brain is not
  up yet), once per appearance of the view and on "Check again" (the model does not read on step
  entry; an overtaken read is dropped by a counter), at the engine address in the saved settings
  at that moment. It preselects the pick on file, else the recommended model, when pulled. A download
  in flight or finished stays the selection across a reload. Continue is blocked only when the engine
  answered and no pulled model is selected and no download started or finished (a line under the list
  says why); an unreachable engine is unknown and never blocks.
- **Download** is an explicit tap, never on step entry or Continue. It goes straight to Ollama's `POST
  /api/pull` (`OllamaEnginePuller`, `EnginePulling`), because `/v1/models/pull` needs the orchestrator and the
  sidecar peer identity, neither up during a first run. It always targets sotto's own engine authority, never
  the proxy. Same rule as the Models pane: finished only on the terminal `success` line; a stream that stops is
  a failed, partial download. A non-200 answer fails with the engine's own `{"error"}` text. Never call it in
  tests. VoiceOver hears quarter milestones of the largest layer only (at most every 10 s), the outcome once,
  and "stopped" when Stop is pressed (`DownloadAnnouncer`, `stoppedTag`); Stop is amber, never coral. An engine
  refusal shows the engine's own text (`describeWorkspaceError`).
- **Persistence** reuses the orchestrator's prefs file: `FileModelPickStore` writes `{"active": <tag or null>}`
  to `~/Library/Application Support/SOTTO/model_prefs.json` (the app sets no `SOTTO_MODEL_PREFS_FILE`) with
  `.atomic` (a unique temp, never the server's `model_prefs.json.tmp`), default file mode like the server's
  writer. Choosing the recommended model writes nothing, except `null` to clear a stale different pick. The pick
  is committed on leaving the step; a failed write keeps the operator there. Never invent a fallback tag in the
  orchestrator. **Trap:** the orchestrator reads the file once at startup, so a pick written while the brain
  runs (Run setup again) applies only after the model engine and brain restart. The step shows that note while
  `/health` answers; there is no restart action (the app has no supervisor seam from the wizard), and the step
  never claims the model is live.
- **Observability proxy** (`routeThroughProxy`, off by default) is a switch above `ollamaHostOverride` and
  `ollamaApiKey` (`ProxyFields`, shared by the step and Settings -> Model engine; the key is a `SecureField`).
  Off keeps the typed values but `serviceConfiguration` applies none of them; on applies them only when the URL
  is a valid http(s) URL. A saved configuration from before the flag loads as on when it already named a proxy.
  The first run saves only the proxy fields (`saveProxyPreferences`), like the launch toggles, and saves nothing
  while the switch is on with a bad URL; the step reports that (`modelStepBlocker`) and holds Continue until the
  URL is valid or the switch is off.

## Supervision

- Default runner is `LaunchdServiceRunner`: each spec becomes a `com.doyled-it.sotto.<service>` LaunchAgent driven by
  `launchctl bootstrap`/`bootout`/`print`, logs in `~/Library/Logs/SOTTO/<service>.{out,err}.log` (the Services pane does
  not tail them; `ProcessServiceRunner` and `ServiceLogStore` remain for the child-process posture). Services survive an
  app quit. `launch` rewrites the plist and reloads the label (retrying `bootstrap` up to 5 times, 1 s apart). `adopt` (tried first by the supervisor, and each monitor tick for
  stopped services the operator did not stop) takes over a running agent whose parsed plist equals what `launch`
  would write, including `SottoExecutableStamp` (executable mtime and size, the top level of a onedir's `_internal`, and the app build), so an update restarts
  instead of fronting a stale binary; it writes nothing. A loaded agent with no pid is starting, not gone (the login
  domain is on-demand-only), so readiness keeps polling, and a timeout of a durable agent keeps it loaded (`.failed`
  with Retry, promoted by the next healthy tick). `bootout` returns once the agent is signalled, so `launch`
  (`async`, on a serial queue: the supervisor actor is never blocked, launches never interleave) polls `pid(label:)`
  until clear (30 s, then `previousInstanceDidNotExit`) before `bootstrap`, which exits 5 over a live agent (a
  duplicate load too, never "already") and always throws. `launchOwned`: a newer start wins, a stop boots out a late agent.
- Fleet: orchestrator, sidecar, Ollama are required; Kokoro and the recognizer are opt-in
  (`ManagedService.isRequired`), their absence is not unhealthy. The recognizer (`sotto-recognizer`,
  loopback 8001, `/health`, 180 s window) is in the fleet only while the Models switch is on
  (`ServiceSpec.defaults(macTranscription:)`; `AppSettingsApplier` must pass it or a save drops it;
  switch-off deletes the plist). `RecognizerModelInstaller`: free-space check (2x archive plus margin), download
  cut off past the pinned size +5%, sha256 before extract, mismatch deleted, `.part` resumed by Range (a refused
  resume or oversized `.part` restarts at 0 once; Cancel keeps `.part` and terminates `tar`, `remove()` deletes
  it, nothing extracts after a cancel). `TarArchiveExtractor` lists first, refuses absolute or `..` paths and
  symlink targets and any entry behind a symlink; the hash is the trust anchor. Tag, pin and size live only in
  `RecognizerModel`. `MacTranscriptionModel`: every mutation (`enable`, `disable`, `removeModel`, `resume`) is one operation on a serial queue that runs to completion before the next, so none interleave and there is no generation or disabling flag; an enable sets a non-idle phase (`.installing` or `.starting`, toggle on, no Cancel while starting) before it queues, so a double click or retry enqueues once; a queued `resume` re-checks `.off` when it runs, so it never overwrites the notice. `startRecognizer()` returns whether the service came up `.running`; a false answer settles `.failed` (not `.active`), keeps `isEnabled` so the next launch retries, and the section offers Retry. `cancelInstall()` and the toggle's Cancel act outside the queue, cancelling the current op and showing `.stopping`, and the op then finishes its own transition (a cancelled install keeps `.part` and settles to `.off`). `disable()`/`removeModel()` cancel a running install, hold `.stopping`, then stop; while one is queued or running a counter refuses enabling, so the stop always follows the start and `removeModel` deletes only after it.
- `adoptExternal` (only Ollama): a healthy instance already on the port is tracked as running-external, with
  no owned process (telemetry `--`, monitor re-probes the endpoint). An adopted instance keeps its own
  binary and env, so sotto's `OLLAMA_KEEP_ALIVE=-1` and MLX build guarantees do not apply. Settings -> Model
  engine "Let sotto run the model engine" (`manageModelEngine`, off by default) turns adoption off; it needs
  no competing Ollama on the port. Bundled services (orchestrator, sidecar) never adopt a foreign instance.
- **The supervisor stands back from Ollama while an autobump lock is live** (`AutobumpLock`, injected
  into `Supervisor`): `~/.local/state/sotto-autobump/{run,switch}.lock` (names and JSON format from
  `eval/autobump/lock.py`), held while the `pid` is alive, its real start time equals `start_time`
  (a recycled pid is stale) and the `deadline` has not passed nor lies over 24 h away. Held means
  state `.heldByAutobump`, no restart, no bootout, no plist rewrite, and `start`, `stop` and `restart`
  refuse (the UI disables the controls), budget untouched. On release a start made during the hold is
  honored (adopt or launch). An unreadable or malformed lock is not held (logged). Only `.ollama`.
- Engine check: `EngineChecker` compares the engine with the pin and yields an `EngineStatus` (`matches`, `differs`,
  `differsInstalled`, `absent`, `unknown`, `unpinned`). The pin is only `pinned_engine` in the bundled `comparison.json`
  (`EnginePin`, read like `ModelRecommendation`); never write a version into Swift, tests (use `9.9.9`), or docs. A dev
  build has no pin and shows nothing. An adopted engine is read from `GET /api/version`; one sotto launches from
  `ollama --version` run with `OLLAMA_HOST` set to sotto's authority (the `client version is` line wins); first run
  tries the API then the binary. No model route is called, and unreadable is `unknown`, never an error. MLX capability
  is inferred from the version match only. Any difference is an amber `EngineNote` ("is running" for an API answer,
  "is installed" for a binary) linking `releases/tag/v<pin>`. It shows on the Ollama detail and the first-run
  dependency row, never blocks or turns coral, and stays outside a combined accessibility element.
- Readiness is `ReadinessCheck` (`.liveness` / `.http` / `.control`). Orchestrator probes
  `GET /health`, **not** `/health/ready`: that calls the model backend, so a down Ollama would
  restart the wrong service in a loop. Sidecar uses the control-socket `status` and passes only
  on `bound: true`. Windows are per-spec (`readinessTimeout`: orchestrator 120 s, speech 180 s,
  Ollama and sidecar 30 s). Keep the orchestrator's 120 s: cold imports take real time.
- Telemetry: **`ri_user_time` / `ri_system_time` are mach absolute time units, not nanoseconds**. Read as ns,
  CPU is 42x too low; `LibprocSamplerTests` guards it. Unmeasured shows `--`, never `0`.
- `ServiceTelemetry.restarts` (shown, operator-reset) is deliberately not `Supervisor.restartCount`
  (the consecutive-failure budget, reset on every healthy tick).

## Lock and panic

- `LockController` (in `Supervisor`) drives `POST /v1/lock` / `/v1/unlock` and reads `/health/ready` through
  `HTTPLockControl` (loopback, configured port). The menu-bar panel has "Lock now", a locked banner with a re-unlock
  key field, and an indicator. The chord Control-Option-Command-L (Carbon `GlobalHotKey`, `PanicHotKey.swift`) locks
  even when sotto is not frontmost. A `409 key_mismatch` from unlock shows a Restore-the-key message
  (`LockController.describe`). The Mac does not unmount volumes; an external script does that.

## Accessibility

- `SottoFont` scales each point size on its own Dynamic Type ramp via `SottoFont.textStyle(forSize:)` (macOS `.footnote`
  is 10pt, `.subheadline` 11pt, so `.system(size: 11)` maps to `.subheadline`). `SottoDesign/Accessibility.swift` has
  `sottoHeading()` and `SottoReadingOrder`. VoiceOver is `test:manual`.
- `slateDim` is 1.5:1 on the canvas: lines and outlines only, text and status dots use `slate`. `ContrastTests`
  computes the ratios and scans `Sources`; the one exception is `SectionPlaceholder`'s symbol, hidden from VoiceOver.
- A selected row is `SottoColor.selectionFill` (never a local amber opacity) plus a semibold title; badges use
  `badgeFill`. Rows sit on `surface0`; before moving a list to another surface, add it to `ContrastTests`.
- A coral filled button puts `sottoOnPeachLabel()` on its label: macOS draws white there (2.3:1).

## Packaging, signing, release

- `scripts/package.sh` has two phases that share only a tarball. `build` runs all dependency code
  (swift, cargo, `scripts/build-orchestrator.sh`: PyInstaller onedir from
  `server/orchestrator/packaging/orchestrator.spec`, private uv env, build-only `packaging` extra,
  `--locked`; the suite probe), assembles the unsigned app, writes `dist/unsigned/sotto-unsigned.tar`
  and `build-manifest.txt`. It **exits non-zero when any signing variable is set** (`SOTTO_CODESIGN_*`,
  `SOTTO_NOTARY_*`, `SOTTO_SIGN_*`, `SOTTO_ANDROID_KEY*`, `SOTTO_RELEASE_ENV`, `SIGN_KEYCHAIN`;
  `signing_variables()` is the one list) and fails on a symlink or special file in the staged app (after
  `resolve_staged_links` copies in-folder recognizer file symlinks). `sign --input TAR --sha256 HEX
  [--manifest FILE]` treats the tar as hostile (the README lists the refusals): it hashes and extracts
  only a private copy, then signs with tools resolved by absolute path (`sys_tool`) under a fixed system
  `PATH` (`sanitize_sign_environment` drops every other variable and imported functions). `--manifest`
  must start with the verified hash and list exactly the Mach-O files found. Relative paths resolve
  against the caller's directory. No mode runs both (`make package`, build child stripped).
- **Keep the phases pure.** `build_phase` must not name a signing variable, `codesign`, a keychain,
  `notarytool`, `hdiutil` or `stage-orchestrator`; `sign_phase` must not run swift, cargo, uv, pip,
  python, gradle, npm or `sotto-package`, nor call a signing tool by bare name. `PackageModesTests`
  checks source and behavior (hostile tars, PATH poison, TOCTOU swap). Test seams:
  `SOTTO_TEST_TOOL_DIR` and, for `stage-orchestrator.sh`, `SOTTO_TEST_CODESIGN` (plain `CODESIGN`
  is ignored); the ops workflow never sets either.
- `stage-orchestrator.sh` verifies every Mach-O is signed with the hardened runtime (a second pass
  by magic bytes fails on any Mach-O `file` missed) and refuses a single binary that sits beside
  `_internal` (pass the folder). It signs in place when SOURCE is already the staged path.
  `SOTTO_ORCHESTRATOR_BIN` is a dev override for the build phase (a prebuilt folder, or a single
  binary in `Contents/MacOS`); `SOTTO_RECOGNIZER_BIN` is the same for the recognizer folder, which
  `SOTTO_STAGE_NAME=sotto-recognizer` stages and signs by the same script. `SOTTO_DIST_DIR` moves output.
- **The two-user split lives in the ops repo.** `release-env.sh run` hides keys from a step's
  environment, not its filesystem. The build user never holds signing files; the sign user runs
  the pinned scripts by absolute path under `env -i` and `/bin/bash -p` (README has the call
  form); the SDK, JDK and Xcode developer dir are unwritable by the build user.
  `scripts/print-signing-hashes.sh CHECKOUT` hashes the executed files in that tree (a trusted
  copy, never the checkout's own) and refuses symlinks; `PrintSigningHashesTests` fails when a
  sign-path script names or sources a repo file it omits. Owner reviews the output diff.
- **The orchestrator folder must not live in `Contents/Helpers`.** codesign treats every entry
  there as nested code, so its data files (`.py`, `.dist-info`) fail the outer app signature.
  Trusted order: `bundledOrchestratorDirectory`, `bundledRecognizerDirectory` (both under Resources),
  then `Contents/MacOS`. A onedir folder missing from it fails `isRunnable` and the service shows `failed`.
- Signing order (sign phase) is inside out: every nested Mach-O (dylibs, `.so`), deepest path first, then
  `sotto-orchestrator` last (hardened runtime; only it gets `Signing/orchestrator.entitlements`), then the
  sidecar, then the app. Never sign the app first or `--deep`. `OrchestratorStagingTests` pins the order
  with a logging codesign stub.
- The frozen build finds `migrations/` through `db.alembic_ini_path()` (`sys._MEIPASS`). A new
  runtime data file or dynamically imported module needs a line in the spec, or the frozen app
  fails only where it is used. Smoke: the stub-engine run in `mac-app/README.md`.
- The orchestrator needs eval data at runtime. `package.sh` stages
  `eval/comparison/<suite>/comparison.json` into `Contents/Resources/EvalData` and fails if it is
  missing; the suite probe (`uv run --locked`) is fatal, with no `v1` fallback. The orchestrator
  spec sets `SOTTO_EVAL_DATA_DIR` from the bundle (`ServiceSpec.bundledEvalDataDirectory`, unset
  for a dev build). Without it every model reads "Not evaluated" and none is recommended.
- The icon is the committed `mac-app/Resources/AppIcon.icns` (regenerate with
  `brand/build-icons.sh`), named by `CFBundleIconFile` via `BundleManifest.iconFile`. The menu-bar
  item stays the live `WaveformGlyph`, a health signal, not the static mark.
- Signing: hardened runtime via `SOTTO_CODESIGN_IDENTITY`. With the three `SOTTO_NOTARY_*`
  credentials, `package.sh` notarizes, staples and verifies (`codesign`/`spctl`). Only the bundled
  Python gets entitlements. Runbook: `mac-app/README.md`.
- **Signing and notary material never goes in repository secrets or the repo**
  (config-and-secrets.md section 5). The release workflow is `release.yml` in the private
  `sotto-ops` repo (a public repo has no self-hosted job). Its `dmg` and `apk` jobs run only on
  the self-hosted macOS runner labeled `sotto-release`, registered to `sotto-ops` alone, as a
  dedicated macOS user. They read `SOTTO_*` from `~/.config/sotto/release.env` and sign from a
  throwaway keychain built from a local `.p12` (`SOTTO_SIGN_P12`) and deleted after, the only
  supported identity source. The login keychain is unreliable for headless `codesign`
  (`errSecInternalComponent`), and the job never touches it. Only non-secret keys go job-wide
  (`release-env.sh print`); the `.p12` and its password reach the keychain step alone (`run`).
  `run` scopes environment variables, not the filesystem: a step can read what its user can read.
- The `apk` job (in `sotto-ops`) builds the phone app (`assembleRelease`, no `signingConfig`) and
  signs it outside Gradle with `app/scripts/sign-apk.sh` (zipalign, apksigner, verify gates the
  upload). The script requires `--sha256` (`--allow-unhashed` is local only, never in a workflow)
  and the pinned build-tools version. Keystore and mode-600 pass files come from `release.env`;
  the keys reach only the preflight and sign steps. Model fetches are hash-pinned
  (`app/scripts/fetch-wake-models.sh` with `app/wakeword-models.sha256`,
  `scripts/fetch-sherpa-models.sh` with `scripts/sherpa-models.sha256`). Runbook: README.
- Release triggers: `workflow_dispatch` only in `sotto-ops`, never push or `pull_request` (it
  would run on the signing runner). `version-bump.yml` here only pushes the `vX.Y.Z` tag (its
  commit carries `[skip ci]`) and cannot dispatch across repos. The owner starts a release in
  `sotto-ops`: `gh workflow run release.yml --repo hey-sotto/sotto-ops --ref main -f tag=vX.Y.Z`.
  That dispatch is the approval: `sotto-ops` is a single-writer private repo, no environment gate.
- Release `resolve` job (hosted `ubuntu-latest`): fails closed unless `sotto-ops` has exactly one
  writer, no outside collaborator, pending invitation or fork, and this repo has an active `v*` tag
  ruleset with no bypass actor that forbids deleting, moving and updating tags (an owner step in
  the README). It then requires a `vX.Y.Z` tag, `VERSION` equal to it, and its commit an ancestor
  of `origin/main`, and outputs one SHA that `dmg` and `apk` check out.
- The in-file `if`, tag checks and preflight are consistency guards, not a boundary against someone
  who can push a branch. The boundary is owner setup (`sotto-ops` README): single-writer private
  repo, a signing runner registered to it alone, a dedicated user, two secrets expiring in 30 days.
- Release privilege: no job writes to `sotto-ops`; checkouts here use `persist-credentials: false`;
  no token sits on the signing machine. Only the hosted `publish` job writes, through
  `SOTTO_RELEASES_TOKEN`: it fills or creates a draft, fails on a published release, never
  overwrites assets. A 401 from either token means it has expired.
- The release pipeline's tests live in `sotto-ops`. Canaries here: the Gradle wrapper jar's pin
  (`test_the_gradle_wrapper_jar_matches_the_pin_in_sotto_ops`) and the Python the ops dmg job
  installs (`test_packaging.py`).
- The `dmg` job forwards `SOTTO_UPDATE_FEED_URL` and `SOTTO_UPDATE_PUBLIC_KEY` (both public, from
  `release.env`) and fails before the build when either is missing or the URL is not HTTPS. The
  documented feed is `https://sotto.doyled-it.com/appcast.xml`, served from `docs/appcast.xml`.
- `scripts/make-appcast.sh` is the owner's offline glue: `sotto-package sign` then `appcast` over the
  draft's `.dmg`, written to `docs/appcast.xml`. It refuses a key in a git work tree or readable by
  group or others, a non-HTTPS URL, and a signature `sotto-package verify` rejects against
  `--public-key` (or `SOTTO_UPDATE_PUBLIC_KEY`); `MakeAppcastScriptTests` uses a throwaway key. Owner
  steps A to F: README, "Owner runbook". No release is published yet, so no feed exists.
- `mac-app/dist/` is git-ignored; `PackagingTests` fails if any build artifact is tracked.
  Human-only: Apple enrollment, Developer ID cert, notary key, the first notarized `.dmg`, the
  clean-Mac install, and making the draft public (#94, #471).

## Updater

- The `Updater` library is sotto's own: Sparkle's appcast format and Ed25519 scheme, not the
  framework, whose signed XPC services no CI job here (no Xcode project) could verify.
- The trust anchor is the signature, never the feed or download host. An item with no
  `sparkle:edSignature`, a non-HTTPS enclosure, or bytes the bundle key did not sign is refused
  before anything touches disk. **Do not add an install path that skips that check.**
- **Do not default a feed URL into a build.** A build checks for updates only when `package.sh`
  got both `SOTTO_UPDATE_FEED_URL` and `SOTTO_UPDATE_PUBLIC_KEY`; a local bundle has no updater
  and Settings says so.
- **No signing private key in this repo or in CI.** `sotto-package keygen | sign | appcast` is the
  release-side flow; the key stays offline.
- The install swaps via a detached helper that waits for quit, moves the live bundle aside, and
  rolls back a failed copy. CI asserts the command sequence, not the relaunch (`test:manual`).
- The bundle is `sotto.app`, the DMG `sotto-<version>.dmg`, the tar `sotto-unsigned.tar`. An install
  made before the rename is still `Sotto.app`: the updater keeps the installed name and finds the
  new bundle in the image by a case-insensitive match (`DiskImageInstaller.imageEntry`), so it never
  relies on the volume's case rules. The data and log directories stay `SOTTO`.
- Async tests wait on the thing itself (a task's `value`, a continuation gate, a `$published.values` loop), never on a
  `Task.yield()` count or a sleep: loaded CI runners flake on those.

## Keeping this file current

Edit it in the same PR as the code it describes; the root `CLAUDE.md` has the rules. Stay under 400 lines.
