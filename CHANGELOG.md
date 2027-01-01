# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project adheres
to [Semantic Versioning](https://semver.org/spec/v2.0.0.html). New versions are
cut automatically when a pull request labeled `version:major`, `version:minor`,
or `version:patch` merges into `main`.

## [Unreleased]

<!-- Released sections are inserted below this marker by the Version Bump workflow, newest first. -->
<!-- Do not remove or edit the marker line. -->
<!-- new-release-below -->

## [0.46.49] - 2027-01-01

### Changed

- docs(roadmap): record contrast and keep-warm results (Version 29) (#141) (@doyled-it)

## [0.46.48] - 2026-12-31

### Changed

- fix(orchestrator): anchor the prompt cache with one request and keep it warm every 60 s (#140) (@doyled-it)

## [0.46.47] - 2026-12-31

### Changed

- fix(mac-app): make dimmed text and status dots readable (#139) (@doyled-it)

## [0.46.46] - 2026-12-31

### Changed

- docs(roadmap): voice tool decision and Mac text contrast (Version 28) (#138) (@doyled-it)

## [0.46.45] - 2026-12-31

### Changed

- docs(roadmap): new orchestration levels (Version 27) (#136) (@doyled-it)

## [0.46.44] - 2026-12-31

### Changed

- fix(mac-app): adopt running launchd agents and survive the on-demand login domain (#135) (@doyled-it)

## [0.46.43] - 2026-12-25

### Changed

- docs(roadmap): autobump installer fix done (Version 26) (#133) (@doyled-it)

## [0.46.42] - 2026-12-25

### Changed

- fix(orchestrator): autobump install download timeout and engine layout (#132) (@doyled-it)

## [0.46.41] - 2026-12-25

### Changed

- docs(roadmap): Ollama 0.40.25 trial and two new issues (Version 25) (#131) (@doyled-it)

## [0.46.40] - 2026-12-24

### Changed

- fix(orchestrator): warm the tool block a restarted phone will render and back off keep-warm (#129) (@doyled-it)

## [0.46.39] - 2026-12-24

### Changed

- feat(app): upload Mac dictation as Opus and log each upload (#126) (@doyled-it)

## [0.46.38] - 2026-12-24

### Changed

- fix(fastpath): stop business contact names vetoing quick commands (#127) (@doyled-it)

## [0.46.37] - 2026-12-24

### Changed

- fix(mac-app): relaunching the app no longer stops a running recognizer (#125) (@doyled-it)

## [0.46.36] - 2026-12-24

### Changed

- fix: ask for the call permission at the point of use and resolve the contact first (#123) (@doyled-it)

## [0.46.35] - 2026-12-24

### Changed

- fix(app): run quick commands on Android and record faults (#122) (@doyled-it)

## [0.46.34] - 2026-12-24

### Changed

- fix(mac-app): find the bundled recognizer executable (#121) (@doyled-it)
- fix(app): let TalkBack speak the Mac transcription switch state once (#120) (@doyled-it)

## [0.46.33] - 2026-12-22

### Changed

- fix(stt): time /health for the phone RTT and scope the audio-to-disk wording (#119) (@doyled-it)

## [0.46.32] - 2026-12-21

### Changed

- fix(app): bound the Mac name span before splicing the phone's name (#118) (@doyled-it)

## [0.46.31] - 2026-12-21

### Changed

- fix(mac-app): stage the recognizer's PyInstaller symlinks as regular files (#116) (@doyled-it)

## [0.46.30] - 2026-12-21

### Changed

- feat(app): keep the phone's resolved contact name in the Mac text (#117) (@doyled-it)

## [0.46.29] - 2026-12-21

### Changed

- feat(app): Mac speech recognition setting and one-time notice (#115) (@doyled-it)

## [0.46.28] - 2026-12-21

### Changed

- docs: record Mac transcription progress and the owner's token rules (Version 24) (#114) (@doyled-it)

## [0.46.27] - 2026-12-21

### Changed

- feat(mac-app): install and supervise the Parakeet recognizer (#111) (@doyled-it)

## [0.46.26] - 2026-12-21

### Changed

- feat(app): use the Mac transcript at endpoint (#113) (@doyled-it)

## [0.46.25] - 2026-12-21

### Changed

- feat(orchestrator): stream the STT uplink to the recognizer (#112) (@doyled-it)

## [0.46.24] - 2026-12-21

### Changed

- refactor(stt): decode Opus with libopus through ctypes instead of PyAV (#110) (@doyled-it)

## [0.46.23] - 2026-12-21

### Changed

- feat(app): add the Opus encoder and chunked upload client for Mac transcription (#109) (@doyled-it)

## [0.46.22] - 2026-12-21

### Changed

- feat(stt): add the Parakeet recognizer service (#108) (@doyled-it)

## [0.46.21] - 2026-12-20

### Changed

- test(sidecar): prove chunked uploads stream through the data bridge (#107) (@doyled-it)

## [0.46.20] - 2026-12-20

### Changed

- docs: specify Mac transcription with Parakeet and update the privacy page (#106) (@doyled-it)

## [0.46.19] - 2026-12-20

### Changed

- docs: add Mac transcription to the production roadmap (Version 23) (#105) (@doyled-it)

## [0.46.18] - 2026-12-20

### Changed

- docs: design for Mac transcription with Parakeet (#104) (@doyled-it)

## [0.46.17] - 2026-12-15

### Changed

- fix: keep the prompt cache warm while the mini is idle (#102) (@doyled-it)

## [0.46.16] - 2026-12-15

### Changed

- fix: warm the prompt the first popup turn sends (#101) (@doyled-it)

## [0.46.15] - 2026-12-15

### Changed

- docs(roadmap): Version 22, owner's phone check passed [skip claude-md] (#100) (@doyled-it)

## [0.46.14] - 2026-12-15

### Changed

- fix: warm the prompt a popup voice turn actually sends (#99) (@doyled-it)

## [0.46.13] - 2026-12-15

### Changed

- fix: keep the wake popup hands-free, with a tap-to-talk button (#98) (@doyled-it)

## [0.46.12] - 2026-12-14

### Changed

- fix: confirm and ask for contacts inside the wake popup, and answer a decline with "Okay." (#97) (@doyled-it)

## [0.46.11] - 2026-12-14

### Changed

- fix: keep prompt cache warming from delaying a voice turn (#96) (@doyled-it)

## [0.46.10] - 2026-12-14

### Changed

- fix: follow streaming replies, give the draft room, and ask for contacts (#94) (@doyled-it)

## [0.46.9] - 2026-12-14

### Changed

- fix: start listening when the wake popup opens and keep its settings from crashing (#93) (@doyled-it)

## [0.46.8] - 2026-12-14

### Changed

- docs(roadmap): record the device-check fixes and Mojeek search (Version 21) (#91) (@doyled-it)

## [0.46.7] - 2026-12-14

### Changed

- feat(deploy): search through the Mojeek API (#90) (@doyled-it)

## [0.46.6] - 2026-12-14

### Changed

- fix: say when a step did not happen and match the header icon to its line (#89) (@doyled-it)

## [0.46.5] - 2026-12-13

### Changed

- feat(app): show the activity header from the start of a turn (#88) (@doyled-it)

## [0.46.4] - 2026-12-13

### Changed

- fix: settle the activity list and say when web search is blocked (#87) (@doyled-it)

## [0.46.3] - 2026-12-13

### Changed

- docs: roadmap Version 20, web search setup merged (#86) (@doyled-it)

## [0.46.2] - 2026-12-13

### Changed

- feat: say when web search needs setup and find a local SearXNG (#85) (@doyled-it)

## [0.46.1] - 2026-12-13

### Changed

- docs: roadmap Version 19, agent activity merged (#84) (@doyled-it)

## [0.46.0] - 2026-12-13

### Changed

- feat: show a live, expandable list of what the agent did on each turn (#83) (@doyled-it)

## [0.45.14] - 2026-12-13

### Changed

- docs: roadmap Version 18, web search setup design agreed (#82) (@doyled-it)

## [0.45.13] - 2026-12-13

### Changed

- docs: agent activity list design and roadmap Version 17 (#81) (@doyled-it)

## [0.45.12] - 2026-12-13

### Changed

- docs(roadmap): add web search setup for v1.0 (Version 16) (#78) (@doyled-it)

## [0.45.11] - 2026-12-13

### Changed

- docs(roadmap): record the phone reconnect device check (Version 15) (#76) (@doyled-it)

## [0.45.10] - 2026-12-12

### Changed

- docs(roadmap): record the sync seq race fix (Version 14) (#75) (@doyled-it)

## [0.45.9] - 2026-12-12

### Changed

- fix(orchestrator): take the SQLite write lock before the sync seq read (#74) (@doyled-it)

## [0.45.8] - 2026-12-11

### Changed

- docs(roadmap): start the sync seq race (Version 13) (#73) (@doyled-it)

## [0.45.7] - 2026-12-11

### Changed

- docs(roadmap): release versions and the reconnect self-heal (Version 12) (#72) (@doyled-it)

## [0.45.6] - 2026-12-11

### Changed

- feat(orchestrator): name the product in lowercase in model-read text (#71) (@doyled-it)

## [0.45.5] - 2026-12-10

### Changed

- fix(sidecar): rebuild the dialer endpoint after repeated failed dials (#70) (@doyled-it)

## [0.45.4] - 2026-12-10

### Changed

- docs(roadmap): add #68 and #67 to the reliability epic (Version 11) (#69) (@doyled-it)

## [0.45.3] - 2026-12-09

### Changed

- fix(eval): run autobump on a Mac the sotto app manages (#65) (@doyled-it)

## [0.45.2] - 2026-12-09

### Changed

- ci: run the Swift gate on the hosted macos-15-intel image (#66) (@doyled-it)

## [0.45.1] - 2026-12-09

### Changed

- docs(roadmap): record Version 10 of the production-readiness plan (#64) (@doyled-it)

## [0.45.0] - 2026-12-09

### Changed

- feat(eval): engine autobump on the mini (#53) (#63) (@doyled-it)

## [0.44.0] - 2026-12-09

### Changed

- feat(eval): engine-pin autobump core, part 1 of 2 (#53) (#62) (@doyled-it)

## [0.43.5] - 2026-12-09

### Changed

- docs(roadmap): record Version 9 of the production-readiness plan (#61) (@doyled-it)

## [0.43.4] - 2026-12-09

### Changed

- docs(eval): design the weekly Ollama engine-pin bump (#60) (@doyled-it)

## [0.43.3] - 2026-12-09

### Changed

- chore(eval): pin the engine to Ollama 0.40.21 and add the Qwen 4 contender (#59) (@doyled-it)

## [0.43.2] - 2026-12-05

### Changed

- fix(orchestrator): stop Lazy.get shadowing the wrapped store's get (#58) (@doyled-it)

## [0.43.1] - 2026-12-05

### Changed

- feat(brand): lowercase s in the lockup wordmark (#57) (@doyled-it)

## [0.43.0] - 2026-12-05

### Changed

- feat: style the product name all lowercase as sotto (#56) (@doyled-it)

## [0.42.0] - 2026-12-05

### Changed

- feat: prepare the Google Play listing and app bundle (#55) (@doyled-it)

## [0.41.2] - 2026-12-05

### Changed

- docs: record roadmap version 8 [skip claude-md] (#54) (@doyled-it)

## [0.41.1] - 2026-12-04

### Changed

- docs: record roadmap version 7 [skip claude-md] (#52) (@doyled-it)

## [0.41.0] - 2026-11-06

### Changed

- feat(mac-app): pins, voice commands and project notes (#456) (@doyled-it)

## [0.40.0] - 2026-11-06

### Changed

- feat(app): pins, projects, voice commands and project notes on the phone (#457) (@doyled-it)

## [0.39.0] - 2026-11-06

### Changed

- feat(orchestrator): project notes in the prompt, automatic extraction, and pre-warm (#455) (@doyled-it)

## [0.38.0] - 2026-11-06

### Changed

- feat(orchestrator): chat pins, hidden wake-word chats, sharing and project notes storage (#453) (@doyled-it)

## [0.37.0] - 2026-11-02

### Changed

- perf(orchestrator): keep the prompt cache warm across voice, text and follow-up turns (#452) (@doyled-it)

## [0.36.0] - 2026-11-02

### Changed

- feat(app): bias speech recognition toward commands and contact names (#451) (@doyled-it)

## [0.35.2] - 2026-11-02

### Changed

- fix(app): keep a conversation in one chat (#449) (@doyled-it)

## [0.35.1] - 2026-11-01

### Changed

- fix: report a relay-free connection as direct when iroh's selection is elsewhere (#429) (@doyled-it)

## [0.35.0] - 2026-10-31

### Changed

- feat(app): sync tool switches both ways, list the Mac's catalog, and confirm out loud (#432) (@doyled-it)

## [0.34.0] - 2026-10-31

### Changed

- feat(orchestrator): serve the phone's sync stream and keep tool control attached (#431) (@doyled-it)

## [0.33.0] - 2026-10-30

### Changed

- feat: web search and weather through a local SearXNG (#430) (@doyled-it)

## [0.32.0] - 2026-10-30

### Changed

- feat: turns use the tool settings, and every deployment turns tools on (#428) (@doyled-it)

## [0.31.0] - 2026-10-30

### Changed

- feat(sidecar): serve the sync protocol behind the trust check (#427) (@doyled-it)

## [0.30.0] - 2026-10-30

### Changed

- feat: title new chats from the first message (#396) (#426) (@doyled-it)

## [0.29.1] - 2026-10-30

### Changed

- fix: keep non-chat models out of the model picker and clear the nav bar (#423) (@doyled-it)

## [0.29.0] - 2026-10-30

### Changed

- feat!: run one model everywhere (#418) (#422) (@doyled-it)

## [0.28.0] - 2026-10-30

### Changed

- feat(eval): single-model evaluations pages from committed data (#415) (#415) (@doyled-it)

## [0.27.0] - 2026-10-30

### Changed

- feat: per-model prompt notes tuned offline (#419) (#421) (@doyled-it)

## [0.26.0] - 2026-10-28

### Changed

- feat(app): back up and restore the store-encryption key (#371) (#417) (@doyled-it)

## [0.25.0] - 2026-08-24

### Changed

- feat: Sotto Evaluation deterministic v1 (model-fitness suite) + packaged baselines (#379) (#398) (@doyled-it)

## [0.24.0] - 2026-08-17

### Changed

- feat(app): reach a background wake through an assistant voice overlay (#388) (#394) (@doyled-it)

## [0.23.0] - 2026-08-05

### Changed

- feat(orchestrator): native /api/chat with thinking off (fix ~7s voice TTFT) (#397) (@doyled-it)

## [0.22.1] - 2026-08-04

### Changed

- feat: model pin residency, keep-alive, and opt-in Sotto-managed Ollama (#395) (@doyled-it)

## [0.22.0] - 2026-08-03

### Changed

- feat(app): wake-word enrollment, per-user calibration, and voice match (#390) (#392) (@doyled-it)

## [0.21.0] - 2026-08-02

### Changed

- feat(app): replace sherpa KWS wake word with a phrase-trained openWakeWord model (TFLite) (#391) (@doyled-it)

## [0.20.2] - 2026-08-01

### Changed

- fix(app): make the wake word actually detect, and survive updates/reboots (#389) (@doyled-it)

## [0.20.1] - 2026-07-31

### Changed

- feat(mac-app): label an adopted external ollama in the Services detail (#387) (@doyled-it)

## [0.20.0] - 2026-07-31

### Changed

- feat(mac-app): adopt an already-running external ollama instead of spawning a duplicate (#384) (@doyled-it)

## [0.19.2] - 2026-07-31

### Changed

- fix(app): show real link status in the drawer footer, not a hardcoded 'Connected' (#383) (@doyled-it)

## [0.19.1] - 2026-07-31

### Changed

- fix(sidecar): cap pairing-ticket direct addresses so the QR stays scannable (#382) (@doyled-it)

## [0.19.0] - 2026-07-30

### Changed

- feat(mac-app): supervise services as durable launchd agents, with proxy routing (#377) (@doyled-it)

## [0.18.1] - 2026-07-29

### Changed

- fix(sidecar): route pairing tickets and stamp X-Sotto-Peer on the data plane (#376) (@doyled-it)

## [0.18.0] - 2026-07-29

### Changed

- feat(app): deliver the store encryption key to the orchestrator over iroh (#369) (@doyled-it)

## [0.17.0] - 2026-07-28

### Changed

- Phase 8: Companion depth and polish: promote to main (#364) (@doyled-it)

## [0.16.0] - 2026-07-27

### Changed

- Phase 7: End-to-end app (daily driver): promote to main (#361) (@doyled-it)

## [0.15.0] - 2026-07-10

### Changed

- feat(app): bind the concrete Shizuku bridge for elevated device actions (#239) (@doyled-it)

## [0.14.0] - 2026-07-10

### Changed

- feat(sidecar): local-socket control.open and control.attach RPC (completes the tool channel) (#235) (@doyled-it)

## [0.13.0] - 2026-07-10

### Changed

- feat(app): Android tool-invocation handler with consent gate (#232) (@doyled-it)

## [0.12.0] - 2026-07-10

### Changed

- feat(orchestrator): ToolChannel over the sidecar control stream (#231) (@doyled-it)

## [0.11.0] - 2026-07-09

### Changed

- feat(mac-app): sidecar control client and SAS pairing UI (#230) (@doyled-it)

## [0.10.0] - 2026-07-08

### Changed

- feat: on-device sherpa-onnx voice, chat UI overhaul, and modality-aware prompt (#228) (@doyled-it)

## [0.9.0] - 2026-07-05

### Changed

- feat: wire voice memory recall and server-side tool dispatch (#210) (@doyled-it)

## [0.8.0] - 2026-07-04

Consolidated release promoting Phases 0 and 2 through 6 onto `main` (the prior
0.2.0 was the Phase 1 text loop). Each phase was reviewed and its findings fixed
before promotion. Cut as a single deliberate reconcile rather than six staggered
tags, since all six landed together.

### Added

- Phase 0: iroh peer-to-peer transport with a Rust sidecar (dial by public key, SAS pairing, trust store, relay fallback) and the orchestrator-side sidecar client (#187).
- Phase 2: native Android chatbot client (Kotlin + Jetpack Compose) with the sidecar `ApiClient` (#200).
- Phase 3: streaming voice loop (STT, LLM, sentence-by-sentence TTS) and the SwiftUI `mac-app` menu-bar supervisor (#201).
- Phase 4: two-tier opt-in tool system with a consent gate, an append-only audit trail, and dispatch (#202).
- Phase 5: packaging and open-source surface: Dockerfiles, compose stacks, CI workflows, and AGPL-3.0 licensing across the tree (#203).
- Phase 6: global memory: capture, embedding and vector index, per-project scoped recall, and forget (#204).

### Changed

- Re-applied the CI cost controls on `main` (single `main` push trigger, path-gated component jobs, the macOS gate on the self-hosted runner).
- Reconciled `CLAUDE.md`, `README.md`, and the design page to the promoted state.

## [0.2.0] - 2026-06-30

### Changed

- Phase 1: Server Text Loop -> main (#127) (@doyled-it)
