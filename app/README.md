# sotto Android app

The native Android client: the always-available voice client and the hands. Kotlin
and Jetpack Compose with Material 3. It claims the Android assistant role, captures
and plays audio, renders chats and projects, and turns the model's tool calls into
device actions through native APIs and the Shizuku bridge.

The Gradle scaffold landed here first (roadmap Phase 2): a single-module Compose app
with a reserved transport package and a wired unit-test source set. The conversation
UI now sits on top of it: an MVI `ConversationViewModel` that folds a streamed chat
completion (docs/specs/api.md section 8) into an immutable `ConversationUiState`, and
a Compose screen that renders assistant replies token-by-token. The same
`ConversationViewModel` also owns project selection: it loads the project list and
caches each bucket's conversation history (a `null` selection is the project-less
"Recent" bucket), so the picker above the transcript swaps the visible conversation
without a refetch. Connection settings and the voice overlay fill in over the
following Phase 2 and Phase 3 issues.

## Build and test

Run from this directory. CI runs the same gate (see `.github/workflows/ci.yml`).

```bash
./gradlew ktlintCheck detekt test   # the component gate (lint, static analysis, unit tests)
./gradlew assembleDebug             # build the debug APK -> app/build/outputs/apk/debug/
```

A local build needs JDK 17 and an Android SDK. Point the SDK at your install with a
`local.properties` file (`sdk.dir=/path/to/Android/sdk`) or the `ANDROID_HOME`
environment variable; `local.properties` is git-ignored and never committed.

## Toolchain (pinned)

Project layout is a Gradle root at `app/` with the application module at `app/app/`
(the conventional Android Studio layout). Versions are centralized in
`gradle/libs.versions.toml`.

| Setting | Value | Notes |
| --- | --- | --- |
| `applicationId` / `namespace` | `com.doyledit.sotto` | Reverse of the project domain (doyled-it.com). |
| `minSdk` | 26 | Android 8.0. Matches the decision-log suggestion. |
| `compileSdk` / `targetSdk` | 36 | Android 16, current stable. |
| Android Gradle Plugin | 8.13.0 | Latest 8.x; AGP 9 major migration deferred. |
| Gradle | 8.13 | Wrapper committed; validated in CI. AGP 8.13 needs Gradle 8.13+. |
| Kotlin | 2.2.0 | Compose compiler via `org.jetbrains.kotlin.plugin.compose`. |
| JDK | 17 | `sourceCompatibility` / `targetCompatibility` / `compilerOptions.jvmTarget`. |
| Compose BOM | 2025.06.01 | |

These follow the REVIEW note in the Decision Log (issue #98) and are open to a human
override: minSdk 26, latest-stable compile/target SDK, JDK 17, current AGP/Gradle.

## Module layout

```
app/
  settings.gradle.kts, build.gradle.kts, gradle.properties   # Gradle root
  gradle/libs.versions.toml                                   # version catalog
  config/detekt/detekt.yml                                    # static-analysis config
  app/                                                        # :app application module
    src/main/java/com/doyledit/sotto/
      MainActivity.kt          # single activity, hosts the selector + conversation
      chat/                    # domain: stream parsing, state, ViewModel (pure/JVM)
      projects/                # domain: project selection + per-project history (pure/JVM)
      ui/conversation/         # the Compose conversation screen
      ui/projects/             # the Compose project selector bar
      ui/theme/SottoTheme.kt   # Material 3 theme wrapper
      transport/               # reserved for the iroh sidecar client (placeholder)
    src/test/java/...          # JVM unit tests (parser, reducer, ViewModel)
```

## Architecture

A thin, smart client over four layers:

- **UI (Compose)**: voice overlay, chat and projects, tools and permissions, setup. Renders state, sends intents down.
- **Domain (pure Kotlin)**: `VoiceLoopController` (the state machine), `ConversationRepository` (offline-first), `ToolExecutor` + `ToolRegistry`, `SyncEngine`.
- **Platform services (Android)**: assistant role, wake-word foreground service, `AudioRecord` + VAD, playback, Shizuku bridge, SMS / alarms / intents.
- **Data**: Room (offline cache) and DataStore (tool toggles, server address, prefs), plus the iroh transport (a direct, end-to-end-encrypted P2P link dialed by the Mac's public key) carrying the API calls to the orchestrator.

Each screen follows unidirectional data flow (MVI). The voice loop is an explicit
state machine (Idle, Listening, Transcribe, Thinking, Speaking, with a side
excursion to Executing) where every active state owns a coroutine scope, so a
barge-in tears it down and returns to Idle.

## Key libraries (planned)

Jetpack Compose + Material 3, Hilt, Kotlin Coroutines + Flow, OkHttp (HTTP + SSE
via `okhttp-sse`, or its raw response body fed to the existing `ChatStreamParser`),
Room + DataStore, WorkManager, `AudioRecord` / `AudioTrack`, sherpa-onnx for all
on-device speech (streaming STT, Kokoro TTS, and the "Hey sotto" keyword spotter),
the Shizuku API, and kotlinx.serialization.

The wake word runs on sherpa's `KeywordSpotter` rather than the openWakeWord /
ONNX Runtime Mobile / LiteRT stack this file first planned: sherpa is already the
app's speech runtime, its spotter is open vocabulary (the phrase is a line of BPE
tokens, not a per-phrase trained model), and it keeps a second inference runtime out
of the APK. The models are fetched by `scripts/fetch-sherpa-models.sh`, not committed.

The off-network text fallback (issue #290) runs Gemma 4 E4B through MediaPipe's LLM
Inference runtime (`com.google.mediapipe:tasks-genai`). Only the runtime ships in the
APK: the multi-gigabyte `.task` bundle is installed into the app's private files dir at
`files/models/<tag with ':' as '-'>.task` (see `llm/EdgeModel.kt`), today by sideloading
with `adb push` plus `run-as`, and later by the in-app download flow in #226. A phone
without the bundle behaves exactly as it did before the fallback existed: no fallback is
offered and an offline link still blocks sending.

The client is single-platform (pure Android, no Kotlin Multiplatform) and talks a
loopback HTTP/1.1 proxy, so OkHttp is the leaner fit: it is the de facto Android
HTTP standard, battle-tested for long-lived streaming, and lighter than a
Ktor-over-OkHttp stack. Ktor stays reserved for the day KMP code sharing is a real
requirement.

See [`../CLAUDE.md`](../CLAUDE.md) and https://sotto.doyled-it.com for the full design.
