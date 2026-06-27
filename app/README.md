# SOTTO Android app

The native Android client: the always-available voice client and the hands. Kotlin
and Jetpack Compose with Material 3. It claims the Android assistant role, captures
and plays audio, renders chats and projects, and turns the model's tool calls into
device actions through native APIs and the Shizuku bridge.

This directory holds the plan until the Gradle project lands (roadmap Phase 2).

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

Jetpack Compose + Material 3, Hilt, Kotlin Coroutines + Flow, Ktor (HTTP + SSE),
Room + DataStore, WorkManager, `AudioRecord` / `AudioTrack`, ONNX Runtime Mobile /
LiteRT for openWakeWord, the Shizuku API, and kotlinx.serialization.

See [`../CLAUDE.md`](../CLAUDE.md) and https://sotto.doyled-it.com for the full design.
