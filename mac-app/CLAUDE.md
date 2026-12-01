# Mac app guide

`mac-app/` is the SwiftPM package (no Xcode project) behind the Sotto Dock app: a three-column
workspace window plus a menu-bar companion that supervises the native services. The root
`CLAUDE.md` still applies.

Gate: `cd mac-app && swiftformat --lint . && swiftlint && swift test`. The Swift gate needs a
native macOS runner (no Xcode on Linux).

## Layout

- `Sources/OrchestratorClient`: HTTP/SSE client for the orchestrator (REST and completions).
- `Sources/SottoWorkspace`: the panes (Chats, Projects, Memory, Models, Services, Devices,
  Settings), each as a `*Service` seam, a `*Model`, and views. First run is `OnboardingModel`.
- `Sources/Supervisor`: `Supervisor`, `ServiceSpec`, `LaunchdServiceRunner`, readiness
  checks, telemetry, `LockController`.
- `Sources/TransportClient`: sidecar control-socket client (pairing, trust, identity).
- Pair window (`Sources/Pairing`): `PairingState.confirming` is the waiting phase ("Confirmed on this
  device. Waiting for the other device. ...") while `driver.confirm(match: true)` is in flight. It has
  no Cancel: `pair.cancel` after `pair.confirm` retracts nothing (both sides still commit if the peer
  confirms), so `PairingModel.cancel()` is inert then and Esc and window close do nothing. A "no"
  (`reject()`) settles on `cancelled` at once and the `match: false` call finishes in the background,
  writing no state, so `begin()` works again. A peer window end arrives as `pairing_mismatch` (one
  message covers it and a "no"), `bad_params` means our own window ended; every failure shows a fixed
  line (raw text is logged), "may or may not have finished" after a sent confirm.
  VoiceOver gets the waiting line once on appear (no live-region trait); coral is for failed only.
- `Sources/SottoMenuBar`: the menu-bar app, `AppDelegate`, panic hot key.
- `Sources/SottoDesign`: tokens, fonts, shared components. `Sources/Updater`, `Sources/Packaging`,
  `Sources/sotto-package`: self-update and the release-side CLI.
- Every dependency sits behind a seam (`HTTPTransport`, `ChatsService`, `ProjectsService`,
  `DevicesService`, `ServiceRunner`, `ProcessSampler`), so the unit gate needs no orchestrator,
  sidecar, or network. Keep new code behind a seam too.

## Transport to the orchestrator

- The app reaches the orchestrator on **loopback**, never through the `sotto/data/1` ALPN. The Mac
  sidecar is the listener and its `tunnel.open` is dialer-only (transport.md 2.6); that ALPN
  carries the phone.
- It still takes its identity from the transport: `SidecarPeerIdentity` reads the Mac's own
  EndpointId from the sidecar for the `X-Sotto-Peer` header. This keeps the orchestrator's
  fail-closed peer check armed. Do not switch it off with `SOTTO_ALLOW_MISSING_PEER`.
- Build `OrchestratorClient`s from the configured orchestrator port, never the hardcoded loopback
  constant.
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
  (`Project.isDefault`). When none is known, re-read the projects first. With still none, show an
  error, never send a null project.
- `load()` auto-opens the newest listed chat, never a hidden one. Opening a hidden chat sends no
  `PATCH`; only Keep (`"hidden": false`) promotes. Pin on a hidden chat sends `pinned: true` and
  `hidden: false` in one patch, since a pin on a hidden chat shows nowhere.
- `OrchestratorClient.updateChat` hand-encodes a presence body (`ChatUpdateBody`) and reads the
  chat instead of sending `{}` when nothing changed, because a pre-PR-4 brain reads `{}` as a
  title clear. `renameChat` always sends the `title` key (a clear is `"title": null`).
- Selecting a chat fires `POST /v1/chats/{id}/warm`; failures are only logged.
- `requestReveal(chatID:)` lets other panes open a chat. The Chats `load()` consumes the request
  whether or not it can honor it, so a request never fires on a later load. It does not
  interrupt the chat already open.
- The Chats pane reads projects only on load and when a move needs an unknown default, never
  after a turn. A failed read keeps the last good list.
- Organization fields decode with documented defaults when absent, so an older brain still lists.
- Open gap: no project filter or model picker in Chats.

## Projects

- **`PATCH` keys on presence, not nullness.** Omitted keeps the value, present replaces it,
  present `null` clears it. Swift carries the three states in `ProjectEdit` / `FieldEdit` and
  hand-encodes the body, because a synthesized `Encodable` cannot tell omit from null.
- `tool_overrides` is a replacement, not a merge. That is the only way to remove an override.
- `DELETE` cascades to chats, messages, scoped `tool_policy` rows, and project memories (sync.md
  9.1). Two paths for one user action must converge.
- Project tool overrides are `tool_policy` rows. A phone tool's picker offers only Default and Off
  (the server answers `422 invalid_tool_policy` to a project `true`), a stored project `true`
  reads as Default, and the Default segment names its resolved value ("Default (on)") from the
  global `GET /v1/tools/policy` `effective` field.
- `setOverride` is refused when the tool catalog could not be read (the endpoint replaces the
  whole map). It drops a stale phone-tool `true` and any key the catalog lacks before sending.
- The pane lists no default project and tags each chat Shared or Private.
- Project notes (`ProjectNotesSection`): the meter is the server's `tokens_used` / `token_cap`,
  notes group by source chat with the phone's rule (`groupNotes`: newest group first, newest note
  first). The note dot is centered on the first line (`NoteRowMetrics`: top aligned, padded by
  half of line height minus dot size, scaled with `@ScaledMetric`, line height measured from the
  same font and cached per size).
- The note edit sheet stays open until the write lands, shows the error otherwise, and refuses
  more than 500 code points counted the server's way (whitespace runs collapsed).
- A notes `404` with code `not_found` means the project is gone: reload the project list. A
  `404` without it is a brain that lacks the route: show the "older brain" notice. A note edit or
  delete `404` re-reads the notes and keeps the error. Any other failure leaves the list alone.
- A note group's chat title, and each project chat row, open that chat through
  `ProjectsPane(onOpenChat:)`.

## Memory

- Runs on `/v1/memories` (memory.md 7). Scope moves as one `MemoryScopeAssignment` (`global` or
  `project(id)`), never two independent fields: the store reads a lone `project_id: null` as
  "unchanged", so a two-step move can strand a row in an invalid pairing.
- "Unsaved" is measured against the last text seeded from the store, not the current row, or a
  row edited from the phone makes an untouched draft look typed-in and Save overwrites the newer
  edit with stale text.
- The pane surfaces a memory whose project is gone (the project delete cascade is not atomic
  across the two stores). Scope pickers leave out the default project and its leftover copies
  (`MemoriesModel.scopeProjects`).

## Models

- Leads with "Sotto is using <tag>". Rows: recommended first (with `Download` when absent), then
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
- Not optimistic: re-read the listing after a rename or revoke. That file is the allowlist.
- Open gap: no pane polls. A change made elsewhere appears at the next list refresh.

## Settings and first run

- `SettingsPane` renders in the workspace and in the Cmd-, scene from one model, so they cannot
  drift. Edit only knobs with a published contract in config-and-secrets.md section 4: a field no
  service reads is a switch that silently does nothing. There is no model-tag field (Models
  owns it).
- **Empty means unset**: an empty relay leaves the variable out of the spec.
- Values reach the fleet through `ServiceConfiguration` and `ServiceSpec.defaults(configuration:)`
  plus `Supervisor.reconfigure(specs:)`; a save lands at each service's next start.
- The sidecar's `SOTTO_SIDECAR_BACKEND` must track the orchestrator port, or peer streams are
  bridged to a closed port while every local health check reads green.
- `ServiceConfiguration` decodes with `decodeIfPresent` so older saved configs load (tools on).
- Tool toggles write through to `PUT /v1/tools/policy` at once, then re-read
  `GET /v1/tools/policy`, so the pane shows the store, not an echo. A `404` shows "the brain is
  older than this app" instead of all-off toggles. `SOTTO_SEARXNG_URL` empty means no
  `web_search`; an enabled-but-withheld switch says "needs a SearXNG URL".
- First run is a sheet (`welcome, dependencies, model, launch, pairing, ready`) whose dependency
  check resolves helpers with `ExecutableLocator`, the same trusted-directory rule the runner
  launches by (bundle, Homebrew, system directories, and the official app's
  `/Applications/Ollama.app/Contents/Resources`, so a declined "install command line" prompt still
  finds Ollama). Unreachable engine is `unknown`, not "no models". Only a definitely-missing
  dependency blocks Continue, and zero models never does (`DependencyReport.blocking` skips `.model`:
  the next step owns the download, and its remedy says "Choose and download one in the next step").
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
- **Download** is an explicit tap, never on step entry or Continue. It goes straight to Ollama's
  `POST /api/pull` (`OllamaEnginePuller`, `EnginePulling`), because `/v1/models/pull` needs the
  orchestrator and the sidecar peer identity, neither up during a first run. It always targets
  Sotto's own engine authority, never the proxy. Same rule as the Models pane: finished only on the
  terminal `success` line; a stream that stops is a failed, partial download. A non-200 answer fails
  with the engine's own `{"error"}` text. Never call it in tests. VoiceOver hears quarter milestones of
  the largest layer only (at most every 10 s), the outcome once, and "stopped" when Stop is pressed
  (`DownloadAnnouncer`, `stoppedTag`); Stop is amber, never coral. An engine refusal shows the
  engine's own text (`describeWorkspaceError`).
- **Persistence** reuses the orchestrator's prefs file: `FileModelPickStore` writes
  `{"active": <tag or null>}` to `~/Library/Application Support/SOTTO/model_prefs.json` (the app
  sets no `SOTTO_MODEL_PREFS_FILE`) with `.atomic` (a unique temp, never the server's
  `model_prefs.json.tmp`), default file mode like the server's writer. Choosing the recommended
  model writes nothing, except `null` to clear a stale different pick. The pick is committed on
  leaving the step; a failed write keeps the operator there. Never invent a fallback tag in the
  orchestrator. **Trap:** the orchestrator reads the file once at startup, so a pick written while
  the brain runs (Run setup again) applies only after the model engine and brain restart. The step
  shows that note while `/health` answers; there is no restart action (the app has no supervisor
  seam from the wizard), and the step never claims the model is live.
- **Observability proxy** (`routeThroughProxy`, off by default) is a switch above
  `ollamaHostOverride` and `ollamaApiKey` (`ProxyFields`, shared by the step and Settings -> Model
  engine; the key is a `SecureField`). Off keeps the typed values but `serviceConfiguration`
  applies none of them; on applies them only when the URL is a valid http(s) URL. A saved
  configuration from before the flag loads as on when it already named a proxy. The first run
  saves only the proxy fields (`saveProxyPreferences`), like the launch toggles, and saves nothing
  while the switch is on with a bad URL; the step reports that (`modelStepBlocker`) and holds
  Continue until the URL is valid or the switch is off.

## Supervision

- Default runner is `LaunchdServiceRunner`: each spec becomes a `com.doyled-it.sotto.<service>`
  LaunchAgent driven by `launchctl bootstrap`/`bootout`/`print`. Services survive an app quit.
  launchd writes logs to `~/Library/Logs/SOTTO/<service>.{out,err}.log`, so the Services log pane
  does not tail them live (`ProcessServiceRunner` and its `ServiceLogStore` ring remain for the
  child-process posture).
- Fleet: orchestrator, sidecar, Ollama are required. Kokoro and whisper are opt-in
  (`ManagedService.isRequired`); their absence is not unhealthy.
- `adoptExternal` (only Ollama): a healthy instance already on the port is tracked as
  running-external, with no owned process (telemetry `--`, monitor re-probes the endpoint). An
  adopted instance keeps its own binary and env, so Sotto's `OLLAMA_KEEP_ALIVE=-1` and MLX
  build guarantees do not apply. Settings -> Model engine "Let Sotto run the model engine"
  (`manageModelEngine`, off by default) turns adoption off; it needs no competing Ollama on the
  port. `ollamaHostOverride` and `ollamaApiKey` route model traffic through a proxy. Bundled
  services (orchestrator, sidecar) never adopt: a stale duplicate is the app's own to restart.
- Engine check (#380): `EngineChecker` compares the engine with the pin and yields an
  `EngineStatus` (`matches`, `differs`, `differsInstalled`, `absent`, `unknown`, `unpinned`). The
  pin is only `pinned_engine` in the bundled `comparison.json` (`EnginePin`, the suite named by
  `suite_version`, read through the same helper as `ModelRecommendation`); never write a version
  into Swift, tests (use a fake like `9.9.9`), or docs. A dev
  build has no pin and shows nothing. An adopted engine is read from `GET /api/version`, one Sotto
  launches from `ollama --version` run with `OLLAMA_HOST` set to Sotto's authority (the command
  asks a server, so without it a foreign Ollama answers; the `client version is` line wins), first
  run tries the API then the binary. No model route is ever called, and unreadable is `unknown`,
  never an error. MLX capability is inferred from the version match only (no direct probe).
  Any difference, older or newer, is an amber `EngineNote`: "is running" for an engine that
  answered the API, "is installed" for a binary, plus a button to the `releases/tag/v<pin>` page.
  It shows on the Ollama detail and the first-run dependency row, not the menu-bar panel, and
  never blocks or turns coral. Keep `EngineNote` outside a combined accessibility element or its
  button is unreachable. `EngineStatusModel` re-reads on a source change or when the engine goes
  from not running to running, and retries `absent`/`unknown` every minute; a stale read is dropped.
- Readiness is `ReadinessCheck` (`.liveness` / `.http` / `.control`). Orchestrator probes
  `GET /health`, **not** `/health/ready`: that calls the model backend, so a down Ollama would
  restart the wrong service in a loop. Sidecar uses the control-socket `status` and passes only
  on `bound: true`. Windows are per-spec (`readinessTimeout`: orchestrator 120 s, speech 180 s,
  Ollama and sidecar 30 s). Keep the orchestrator's 120 s: cold imports take real time.
- Telemetry: **`ri_user_time` / `ri_system_time` are mach absolute time units, not nanoseconds**
  (on Apple Silicon one unit is 125/3 ns). Reading them as ns reports CPU about 42x too low;
  `LibprocSamplerTests` guards it. CPU is not clamped at 100. Unmeasured renders `--`, never `0`.
- `ServiceTelemetry.restarts` (shown, operator-reset) is deliberately not `Supervisor.restartCount`
  (the consecutive-failure budget, reset on every healthy tick).

## Lock and panic

- `LockController` (in `Supervisor`) drives `POST /v1/lock` / `/v1/unlock` and reads
  `/health/ready` through `HTTPLockControl` (loopback, configured port). The menu-bar panel has
  "Lock now", a locked banner with a re-unlock key field, and an indicator. The system-wide chord
  Control-Option-Command-L (Carbon `GlobalHotKey`, `PanicHotKey.swift`) locks even when Sotto is
  not frontmost. A `409 key_mismatch` from unlock is shown as "The key does not match this Mac's
  data. Restore the key from the phone's backup." (`LockController.describe`). The Mac does not
  unmount volumes; an external script does that after the lock.

## Accessibility

- `SottoFont` scales each point size on its own Dynamic Type ramp via
  `SottoFont.textStyle(forSize:)`. macOS `.footnote` is 10pt and `.subheadline` is 11pt, so a
  fixed `.system(size: 11)` maps to `.subheadline`. `SottoDesign/Accessibility.swift` has
  `sottoHeading()` and the named `SottoReadingOrder` for the split view.
- A real VoiceOver pass is `test:manual`.

## Packaging, signing, release

- `scripts/package.sh` has two phases that share only a tarball. `build` runs all dependency code
  (swift, cargo, `scripts/build-orchestrator.sh`: PyInstaller onedir from
  `server/orchestrator/packaging/orchestrator.spec`, private uv env, build-only `packaging` extra,
  `--locked`; the suite probe), assembles the unsigned app and writes `dist/unsigned/Sotto-unsigned.tar`
  and `build-manifest.txt`. It **exits non-zero when any signing variable is set**
  (`SOTTO_CODESIGN_*`, `SOTTO_NOTARY_*`, `SOTTO_SIGN_*`, `SOTTO_ANDROID_KEY*`, `SOTTO_RELEASE_ENV`,
  `SIGN_KEYCHAIN`; `signing_variables()` is the one list) and fails on a symlink or special file in
  the staged app. `sign --input TAR --sha256 HEX [--manifest FILE]` treats the tar as hostile: copy
  to a private dir, hash and extract only the copy, list first (relative names, no `..`, only regular
  files and dirs, no setuid), extract without owners or metadata, re-check the tree, then sign.
  Tools resolve by absolute path (`sys_tool`) under a fixed system `PATH`, every other variable is
  dropped (`sanitize_sign_environment`) and imported shell functions are purged. `--manifest` must
  start with the verified hash and list exactly the Mach-O files found. Relative paths resolve
  against the caller's directory. No mode runs both (`make package`, build child stripped).
- **Keep the phases pure.** `build_phase` must not name a signing variable, `codesign`, a keychain,
  `notarytool`, `hdiutil` or `stage-orchestrator`; `sign_phase` must not run swift, cargo, uv, pip,
  python, gradle, npm or `sotto-package`, nor call a signing tool by bare name. `PackageModesTests` checks source and behavior (hostile tars, PATH poison, TOCTOU swap).
  Test seams: `SOTTO_TEST_TOOL_DIR` and, for `stage-orchestrator.sh`, `SOTTO_TEST_CODESIGN`
  (plain `CODESIGN` is ignored). The ops workflow never sets either.
- `stage-orchestrator.sh` verifies every Mach-O is signed with the hardened runtime (a second pass
  by magic bytes fails on any Mach-O `file` missed) and refuses a single binary that sits beside
  `_internal` (pass the folder). It signs in place when SOURCE is already the staged path.
  `SOTTO_ORCHESTRATOR_BIN` is a dev override for the build phase (a prebuilt folder, or a single
  binary staged in `Contents/MacOS`). `SOTTO_DIST_DIR` moves the output. Clean-Mac smoke is human.
- **The two-user split is the ops repo's design, not this repo's pipeline.** `release-env.sh run`
  hides keys from a step's environment, not its filesystem, and this repo's `release.yml` runs the
  build and sign phases as one user with the signing keychain unlocked, which is no boundary. The
  ops design: the build user never holds signing files, the sign user runs the pinned scripts by
  absolute path under `env -i` and `/bin/bash -p` (README has the call form), and the SDK, JDK and Xcode developer dir are unwritable by the build
  user. `scripts/print-signing-hashes.sh CHECKOUT` hashes the executed files in that tree (a trusted
  copy, never the checkout's own) and refuses symlinks; `PrintSigningHashesTests` fails when a
  sign-path script names or sources a repo file it omits. Owner reviews the output diff.
- **The orchestrator folder must not live in `Contents/Helpers`.** codesign treats every entry
  there as nested code, so the folder's data files (`.py`, `.dist-info`) fail the outer app
  signature ("code object is not signed at all"). `ProcessServiceRunner.bundledOrchestratorDirectory`
  names the Resources path; it is the first trusted directory, then `Contents/MacOS` (sidecar).
- Signing order (sign phase) is inside out: every nested Mach-O (dylibs, `.so`), deepest path first,
  then the `sotto-orchestrator` executable last, all with the hardened runtime. Only that executable
  gets `Signing/orchestrator.entitlements`; then the sidecar, then the app. Do not sign the app first or
  `--deep`-sign it. `OrchestratorStagingTests` pins the order with a logging codesign stub.
- The frozen build finds `migrations/` through `db.alembic_ini_path()` (`sys._MEIPASS`). A new
  runtime data file or dynamically imported module needs a line in the spec, or the frozen app
  fails only at the point it is used. The smoke is the stub-engine run in `mac-app/README.md`.
- The orchestrator needs eval data at runtime. `package.sh` stages
  `eval/comparison/<suite>/comparison.json` into `Contents/Resources/EvalData` and fails if it is
  missing. The suite name is probed with `uv run --locked` and the probe is fatal (no `v1`
  fallback); the orchestrator spec sets `SOTTO_EVAL_DATA_DIR` from the bundle
  (`ServiceSpec.bundledEvalDataDirectory`, unset for a dev build). Without it every model reads
  "Not evaluated" and none is recommended.
- The icon is the committed `mac-app/Resources/AppIcon.icns` (regenerate from `brand/` with
  `brand/build-icons.sh`), named by `CFBundleIconFile` via `BundleManifest.iconFile`. The
  menu-bar item stays the live `WaveformGlyph`, a health signal, not the static mark.
- Signing: hardened runtime via `SOTTO_CODESIGN_IDENTITY`. With the three `SOTTO_NOTARY_*` App
  Store Connect credentials, `package.sh` notarizes and staples the app and `.dmg`, then verifies
  with `codesign`/`spctl`. The bundled Python gets `Signing/orchestrator.entitlements`; nothing
  else gets special entitlements. Runbook: `mac-app/README.md`.
- **Signing and notary material never goes in repository secrets or the repo**
  (config-and-secrets.md section 5). The release workflow is not in this repo: it is
  `release.yml` in the private `sotto-ops` repo (a public repo has no self-hosted job). Its
  `dmg` and `apk` jobs run only on the self-hosted macOS runner labeled `sotto-release`,
  registered to `sotto-ops` alone, which runs as a dedicated macOS user. They read `SOTTO_*`
  from `~/.config/sotto/release.env` and sign from a throwaway keychain built from a local
  `.p12` (`SOTTO_SIGN_P12`) and deleted after, the only supported identity source. The login
  keychain is unreliable for headless `codesign` (`errSecInternalComponent`), and the job
  never touches it. Only non-secret keys go job-wide (`release-env.sh print`); the `.p12` and
  its password reach the keychain step alone (`run`). `run` scopes environment variables, not
  the filesystem: a build step on that machine can read what its user can read, so never
  describe the key as hidden from the build. Splitting build from sign is a later round.
- The `apk` job in the same workflow (in `sotto-ops`) builds the phone app (`assembleRelease`,
  no `signingConfig`) and signs it outside Gradle with `app/scripts/sign-apk.sh` (zipalign,
  apksigner, verify gates the upload; it requires `--sha256`, `--allow-unhashed` is local only and never in
  a workflow, and it uses the pinned build-tools version), using a keystore and mode-600 pass files named in
  `release.env`; the keys reach only the preflight and sign steps. Wake-word models come from
  `app/scripts/fetch-wake-models.sh` (hashes in `app/wakeword-models.sha256`); the sherpa AAR
  and model archives from `scripts/fetch-sherpa-models.sh`, which checks each against
  `scripts/sherpa-models.sha256`. Runbook: `mac-app/README.md`, "Android release APK".
- Release triggers: `workflow_dispatch` only in `sotto-ops`, no push or `pull_request` trigger
  (never add one: it runs on the signing runner). `version-bump.yml` here only pushes the
  `vX.Y.Z` tag (its commit carries `[skip ci]`, so the tag push fires nothing) and cannot
  dispatch across repos. The owner starts a release by dispatching in `sotto-ops`:
  `gh workflow run release.yml --repo <org>/sotto-ops --ref main -f tag=vX.Y.Z`. That dispatch
  is the approval: `sotto-ops` is a single-writer private repo with no environment gate (a
  Free or Team organization has no reviewer gate for a private repo).
- Release `resolve` job (hosted `ubuntu-latest`): fails closed unless `sotto-ops` has exactly
  one writer (the dispatcher), no outside collaborator, no pending invitation and no fork, and
  this repo has an active `v*` tag ruleset with no bypass actor that forbids deleting, moving
  and updating tags (an owner step in the README, required). It then requires the tag to match
  `vX.Y.Z`, `VERSION` to equal it, and its commit to be an ancestor of this repo's
  `origin/main`, and outputs one SHA; `dmg` and `apk` check out that SHA of this repo.
- The in-file `if`, tag checks and preflight are consistency guards, not a boundary against
  someone who can push a branch (`--ref <branch>` runs that branch's copy of the file). The
  real boundary is owner setup (the `sotto-ops` README): a single-writer private repo, the
  signing runner registered to it alone (and a runner group limited to
  `<org>/sotto-ops/.github/workflows/release.yml@refs/heads/main` where groups exist), the
  dedicated runner user, and two repository secrets that expire in 30 days at most.
- Release privilege: no job holds a write permission on `sotto-ops`, and every checkout of this
  repo uses `persist-credentials: false`. `resolve` and `publish` run on hosted runners, so no
  token ever sits on the signing machine. Only `publish` (`needs: [resolve, dmg, apk]`, no
  repository code) writes, through `SOTTO_RELEASES_TOKEN` (contents: write on this repo only,
  a repository secret, read by one step). It fills a draft and creates one only when no
  release exists; it fails on a published release and never overwrites its assets. A 401 from
  either token stops the run with a message that the token has expired.
- The release pipeline's tests live in `sotto-ops` (`uv run pytest` there), not here. Facts that
  span the two repos: the Gradle wrapper jar's SHA-256 is pinned in the ops `release.yml` (this repo
  holds a canary test, `test_the_gradle_wrapper_jar_matches_the_pin_in_sotto_ops`, so a regenerated
  jar fails here and says to update the pin there), and the ops dmg job installs the Python that
  `ci.yml` tests (canary in `test_packaging.py`).
- The `dmg` job forwards `SOTTO_UPDATE_FEED_URL` and `SOTTO_UPDATE_PUBLIC_KEY` from `release.env`
  (both public) to `package.sh`, and a step before the build fails the job when either is missing or
  the URL is not HTTPS. Nothing in the repo defaults a feed URL; the documented value is
  `https://sotto.doyled-it.com/appcast.xml` (README, `release.env`), served from `docs/appcast.xml`.
  The ops repo's tests pin the key names, the step order and the HTTPS check.
- `scripts/make-appcast.sh` is the owner's offline glue: `sotto-package sign` then `appcast` over the
  draft's `.dmg`, written to `docs/appcast.xml`. It refuses a key inside any git work tree, a key
  readable by group or others, a non-HTTPS URL, and a signature that `sotto-package verify` rejects
  against `--public-key` (or `SOTTO_UPDATE_PUBLIC_KEY`, required). `MakeAppcastScriptTests` runs it
  with a throwaway key. The owner's steps A to F are in `mac-app/README.md`, "Owner runbook".
- Runbook step F gates publishing on an anonymous `curl -fsSIL` of the enclosure: a private repo's
  release 404s for strangers until the owner settles hosting.
- `mac-app/dist/` is git-ignored and `PackagingTests` fails the gate if any `.app`, `.dmg`, or
  `dist/` artifact is tracked.
- Human-only: Apple enrollment, Developer ID cert, notary key, the first notarized `.dmg` with the
  orchestrator under `Contents/Resources`, the clean-Mac install, and making the draft public (#94, #471).

## Updater

- The `Updater` library is Sotto's own. It keeps Sparkle's appcast format and Ed25519 scheme (an
  existing Sparkle feed works) but not the framework: `mac-app` has no Xcode project, and
  Sparkle's embedded, signed XPC services could not be verified by any CI job here.
- The trust anchor is the signature, never the feed or download host. An item with no
  `sparkle:edSignature`, a non-HTTPS enclosure, or bytes the bundle key did not sign is refused
  before anything touches disk. **Do not add an install path that skips that check.**
- **Do not default a feed URL into a build.** A build checks for updates only when `package.sh`
  got both `SOTTO_UPDATE_FEED_URL` and `SOTTO_UPDATE_PUBLIC_KEY`; a local `make package` bundle
  has no updater and Settings says so.
- **No signing private key in this repo or in CI.** `sotto-package keygen | sign | appcast` is the
  release-side flow; the key stays offline.
- The install swaps via a detached helper that waits for quit, moves the live bundle aside, and
  rolls back a failed copy. CI asserts the command sequence, not the relaunch (`test:manual`).
  No release is published yet, so no feed exists.
- Async tests wait on the thing itself (a task's `value`, a fake's continuation gate, a `$published.values` loop), never on a fixed count of `Task.yield()` or a sleep. CI runners are loaded and a count that passes locally flakes there.

## Keeping this file current

Edit this file in the same PR as the code it describes. Replace stale lines instead of appending
new ones. Record current behavior and traps, not history. Keep it under 400 lines.
