# sotto testing and verification contract

> Status: living contract. This document is authoritative for how sotto work is tested, tiered, and accepted. When it disagrees with `docs/index.html`, the design page is the intent and this file should be corrected. Update this file in the same PR that changes the behavior it describes.

## 0. Why this document exists

sotto is built by autonomous agents and humans working from the same GitHub issue queue (see `docs/plans/autonomous-execution.md`). An agent can write and run code, but it cannot speak into a phone, hold a Mac mini, judge whether a reply "sounds right," or decide that recall quality is good enough to ship. This contract draws the line between what a machine may close on its own and what it must hand to a person, and it pins the golden-path tests that prove each milestone actually works.

The contract is written so that two independent agents, one implementing the client side and one implementing the server side, can build against it and produce compatible code without further coordination. Where a wire format or payload shape matters, it is given concretely with an example.

## 1. The three test tiers

Every test, and every issue that ships testable behavior, carries exactly one tier label. The tier is a statement about what is required to run the test to a pass/fail verdict, not about how important the test is.

### `test:ci`: fully automatable

Runs to a deterministic verdict with no GPU, no Neural Engine, no microphone, no speaker, no phone, and no human judgment. Every external dependency is mocked, faked, or replaced with a deterministic stand-in. These run in GitHub Actions on `ubuntu-latest` and gate every PR.

Belongs here:

- Unit tests for the orchestrator (`server/orchestrator`), the Rust sidecar's protocol layer, the Android client's view models and state machine, and the Swift supervisor's non-hardware logic.
- The `ChatStore` contract test suite, run against both the SQLite and Postgres implementations (section 5).
- OpenAI-compatible HTTP surface tests, including SSE streaming framing, driven against a fake model backend (section 6).
- Sidecar protocol conformance tests over the local socket against a fake iroh transport (section 7).
- Alembic migration round-trip tests (upgrade to head, downgrade to base, re-upgrade) on an ephemeral database.
- Audio-pipeline tests that use pre-recorded fixture audio and fake STT/TTS engines, asserting on framing and ordering rather than on acoustic quality.

A test is only `test:ci` if a fresh CI runner with no secrets and no hardware can produce the same verdict every time. If it needs a real model, real GPU, or a human ear, it is not `test:ci`.

### `test:hardware`: needs the real machine

Runs to an objective pass/fail, but only on real sotto hardware: a Mac mini (Apple Silicon) for Metal and the Neural Engine, or a Linux + NVIDIA box for the in-container GPU path. No human judgment is required to read the result, but a human (or a self-hosted hardware runner) must execute it.

Belongs here:

- Real model load and inference: the selected Gemma 4 model via Ollama/MLX, Parakeet TDT 0.6B v2 on the Mac, whisper.cpp on Metal, Kokoro via Kokoro-FastAPI.
- Latency-budget assertions against the numbers in the design (for example STT in the ~100–200ms class, LLM time-to-first-token ~400ms, Kokoro first-chunk ~150ms). These are objective thresholds, but they only mean anything on real silicon.
- Memory-footprint checks (the selected model fitting in 48GB unified memory alongside the speech pipeline).
- The container GPU path on Linux + NVIDIA (`deploy/compose.linux-nvidia.yml`).

These never gate a PR automatically because the default CI runner cannot execute them. They are tracked as part of milestone acceptance and run on a self-hosted runner or by hand.

### `test:manual`: needs a human

Cannot reach a verdict without a person doing something a machine cannot: speaking, listening, carrying a phone onto a cellular network, exercising a physical gesture, or making a taste call about whether output is good.

Belongs here:

- End-to-end voice turns judged by ear (does the spoken reply sound natural, start fast enough, and contain no markdown artifacts).
- The phone reaching the Mac directly over iroh from a real cellular connection, including relay fallback when hole-punching fails.
- The Android assistant-role gesture invocation and the permission screens.
- Barge-in feel (start talking, the assistant stops and listens).
- Scope-leakage spot checks and recall-quality judgments in phase 6 (section 9), where the harness produces signals but a human accepts the result.

## 2. The autonomy boundary

This is the load-bearing rule of the contract.

**An autonomous runner may close an issue only if every acceptance test for that issue is `test:ci` and all of them pass in the gate.** Closing means relabeling the issue `status:done` and letting its PR auto-merge into the `milestone/phase-N` integration branch on green.

**If an issue carries any `test:hardware` or `test:manual` acceptance test, the runner may not close it.** It must:

1. Implement and land everything that is `test:ci`, with those tests green.
2. Relabel the issue `status:needs-human`.
3. Post an acceptance checklist as a comment (template in section 3), listing each non-CI test, exactly how to run it, and the expected result.
4. Append the decision and the blocker reason to the milestone Decision Log issue, and move on to the next ready issue.

A human runs the checklist, checks the boxes, and only then is the issue closed. The runner never self-certifies hardware or manual behavior, never marks a `test:manual` item passed, and never weakens a test's tier to make an issue closable. Re-tiering a test from `test:hardware`/`test:manual` to `test:ci` is itself a human decision and must be justified in the PR description.

Model-tag acquisition is explicitly a human task. The Gemma 4 and Parakeet tags named in the design are **not yet verified as real, pullable tags**. No agent may assume a given `ollama pull` string resolves. Any issue that depends on a concrete model tag is `status:needs-human` until a person verifies and records the exact working tag (and its quantization) in the Decision Log. CI must never require a real model pull; it uses fakes.

## 3. Acceptance-checklist template

When a runner hands an issue to a human, it posts a comment in this exact shape so the human knows precisely what to do and what counts as success.

```markdown
## Human acceptance required

CI-tier work is complete and green on this PR. The following cannot be
verified by an autonomous runner.

### test:hardware
- [ ] <id>: <one-line description>
  - Run: `<exact command or steps>`
  - Hardware: <Mac mini | Linux+NVIDIA>
  - Expect: <objective threshold or observable result>

### test:manual
- [ ] <id>: <one-line description>
  - Steps: <numbered, reproducible steps a person performs>
  - Expect: <what a correct result looks/sounds like>
  - Taste call: <yes/no: is judgment required?>

When every box is checked, set this issue to `status:done` and merge.
```

## 4. The CI gate (what `test:ci` actually runs)

The gate is exactly the per-component commands in `CLAUDE.md` and `.github/workflows/ci.yml`. These three files (the CI workflow, `.pre-commit-config.yaml`, and the gate commands in `CONTRIBUTING.md`) must stay in sync in any commit that changes one.

```bash
# server/orchestrator  (Python 3.13+, uv)
cd server/orchestrator
uv sync --all-extras --dev
uv run ruff format --check .
uv run ruff check .
uv run pytest -q

# app  (once the Gradle project exists)
./gradlew ktlintCheck detekt test

# mac-app  (once the Swift package exists)
swiftformat --lint . && swiftlint && swift test

# sidecar  (once the Rust crate exists)
cargo fmt --check && cargo clippy -- -D warnings && cargo test
```

A green gate means every `test:ci` test for the touched component passed and formatting/lint are clean. Nothing else is required for an autonomous merge into the integration branch. The single per-milestone PR into `main` is a human checkpoint.

## 5. The `ChatStore` contract test (shared across backends)

`server/orchestrator/src/orchestrator/store.py` defines the `ChatStore` ABC. The design pins SQLite as the default/native store and Postgres as the container variant, with migrations via Alembic. Both must satisfy one shared contract test so the orchestrator is genuinely backend-agnostic.

### Canonical contract suite

The single shared suite is `server/orchestrator/tests/test_chatstore_contract.py`. It encodes the behavioral guarantees of `docs/specs/data-and-rest.md` section 5.3 once and runs them against every backend; that spec (section 5.4) is the source of truth for the persistence contract, and this section is its testing-tier companion. When the two disagree, fix `data-and-rest.md` and mirror it here in the same PR.

### Implementations under test

- `SqlChatStore`: the one SQLAlchemy-backed store. Pointed at a SQLite URL (a file, or `:memory:` in tests) it is the default native store on the Mac; pointed at a Postgres URL it is the container-stack variant. One class, one schema, one set of Alembic migrations, not two implementations.
- `InMemoryChatStore`: the existing dev/test fake; it must also pass the contract so the contract itself stays honest. It is the only backend allowed to skip the durability leg, since it has nowhere to persist.

### Contract shape

The suite is parameterized over a store factory fixture and runs the identical assertions against every backend, so adding a new backend means registering one fixture parameter, never writing new test code. SQLite and in-memory run as pure `test:ci`. Postgres runs in CI against an ephemeral container service (a database container is not GPU/hardware, so it stays `test:ci`); the Postgres parameter is marked `postgres` and skips when `SOTTO_TEST_PG_URL` is unset (local runs), so a local `uv run pytest` exercises only memory and SQLite while the full CI gate, which sets that variable against a Postgres service, exercises all three. If a particular CI environment cannot start the Postgres service, that parameter is skipped there and run on the self-hosted runner instead, but it is never deleted.

```python
import pytest

@pytest.fixture(params=["memory", "sqlite", "postgres"])
def store(request) -> ChatStore:
    # build the implementation, run Alembic migrations to head for the
    # backed stores, yield, then tear down the ephemeral database.
    ...

def test_create_and_get_project(store: ChatStore) -> None:
    p = store.create_project("Home")
    assert store.get_project(p.id) == p

def test_get_unknown_project_returns_none(store: ChatStore) -> None:
    assert store.get_project("nope") is None

def test_create_chat_requires_existing_project(store: ChatStore) -> None:
    with pytest.raises(KeyError):
        store.create_chat("missing-project")

def test_append_message_requires_existing_chat(store: ChatStore) -> None:
    with pytest.raises(KeyError):
        store.append_message("missing-chat", Message(role="user", content="hi"))

def test_messages_round_trip_in_order(store: ChatStore) -> None:
    p = store.create_project("Home")
    c = store.create_chat(p.id)
    store.append_message(c.id, Message(role="user", content="hello"))
    store.append_message(c.id, Message(role="assistant", content="hi there"))
    got = store.get_chat(c.id)
    assert [m.content for m in got.messages] == ["hello", "hi there"]
    assert [m.role for m in got.messages] == ["user", "assistant"]
```

### Contract invariants (must hold for every backend)

1. `create_project` returns a `Project` with a unique non-empty `id`; the project is immediately retrievable by that `id`.
2. `get_project` / `get_chat` return `None` (never raise) for unknown ids.
3. `create_chat` raises `KeyError` if the project does not exist.
4. `append_message` raises `KeyError` if the chat does not exist.
5. Messages within a chat preserve insertion order and round-trip `role`, `content`, and `created_at`.
6. The backed stores persist across a fresh store instance pointed at the same database (the phase-1 restart test, section 8).
7. Identifiers are opaque strings (UUIDv4 today); no backend may impose a different id type on a call site.

### Migrations

Schema for the backed stores is owned by Alembic. The migration round-trip test (`upgrade head` then `downgrade base` then `upgrade head` on an ephemeral database) is `test:ci`. A new migration must accompany any schema-affecting change to a backed store in the same PR. The SQLite and Postgres migration trees stay feature-equivalent: a column or table added for one is added for the other, with backend-appropriate types (for example, vector columns use `sqlite-vec` virtual tables on SQLite and `pgvector` on Postgres, see section 9).

## 6. OpenAI-compatible HTTP surface (server side)

The orchestrator exposes `POST /v1/chat/completions`. The phone is the client. Both the non-streamed and streamed shapes are pinned here so client and server agents agree.

### Non-streamed

Request:

```json
{
  "model": "sotto",
  "messages": [
    {"role": "system", "content": "Plain speech only. No markdown."},
    {"role": "user", "content": "What's the capital of France?"}
  ],
  "stream": false
}
```

Response (`200`, `application/json`):

```json
{
  "id": "chatcmpl-2f1c9a7e8b3d4f0e9a1c2b3d4e5f6071",
  "object": "chat.completion",
  "created": 1782950400,
  "model": "gemma4:26b-mlx",
  "choices": [
    {"index": 0, "message": {"role": "assistant", "content": "Paris."}, "finish_reason": "stop"}
  ],
  "usage": {"prompt_tokens": 18, "completion_tokens": 1, "total_tokens": 19}
}
```

`test:ci`: assert the response validates against `ChatCompletionResponse`, `object == "chat.completion"`, exactly one choice with `index == 0`, role `assistant`, and a `finish_reason` of `"stop"`. The model backend is faked; no real Gemma is loaded.

### Streamed (`"stream": true`)

The response is `Content-Type: text/event-stream`. Each event is a `data:` line carrying one `chat.completion.chunk` JSON object. The first chunk carries the role, subsequent chunks carry `content` deltas, the final data chunk carries an empty delta with `finish_reason: "stop"`, and the stream terminates with a literal `data: [DONE]` sentinel. This is the OpenAI SSE convention, and it is what lets TTS start speaking on the first sentence rather than waiting for the whole reply.

```
data: {"id":"chatcmpl-2f1c9a7e","object":"chat.completion.chunk","created":1782950400,"model":"gemma4:26b-mlx","choices":[{"index":0,"delta":{"role":"assistant"},"finish_reason":null}]}

data: {"id":"chatcmpl-2f1c9a7e","object":"chat.completion.chunk","created":1782950400,"model":"gemma4:26b-mlx","choices":[{"index":0,"delta":{"content":"Paris"},"finish_reason":null}]}

data: {"id":"chatcmpl-2f1c9a7e","object":"chat.completion.chunk","created":1782950400,"model":"gemma4:26b-mlx","choices":[{"index":0,"delta":{"content":"."},"finish_reason":null}]}

data: {"id":"chatcmpl-2f1c9a7e","object":"chat.completion.chunk","created":1782950400,"model":"gemma4:26b-mlx","choices":[{"index":0,"delta":{},"finish_reason":"stop"}]}

data: [DONE]

```

`test:ci` framing rules (asserted against a fake backend that emits a fixed token list):

1. `Content-Type` is `text/event-stream`.
2. Each non-sentinel event body parses as JSON. Chunk-shaped events have `object == "chat.completion.chunk"`; any `sotto.activity` event (`object == "sotto.activity"`) is skipped by rules 3 to 5, which count chunk-shaped JSON only.
3. Exactly one chunk carries `delta.role == "assistant"`, and it precedes all content chunks.
4. Concatenating every `delta.content` in arrival order reconstructs the full non-streamed reply byte-for-byte.
5. Exactly one chunk carries `finish_reason == "stop"`, and it is the last chunk-shaped JSON.
6. The stream ends with the literal line `data: [DONE]`.
7. The same `id` appears on every chunk of one response.

FastAPI serves this with a `StreamingResponse` over an async generator; the test consumes the raw byte stream and asserts on framing, never on model quality.

## 7. The iroh sidecar contract (transport)

Transport is iroh: peer-to-peer QUIC, dialed by the Mac's 32-byte Ed25519 public key (the iroh `NodeId`/`EndpointId`), with a self-hostable relay used only as a fallback when direct hole-punching fails. This is not Tailscale, not Mullvad, and not a system VPN. iroh 1.0 ships official Swift, Kotlin, and Python bindings, but sotto deliberately does **not** use per-language FFI. Instead there is **one small Rust sidecar daemon** that owns the iroh endpoint and exposes a local IPC socket. The Python orchestrator, the Kotlin app, and the Swift supervisor are all clients of that one sidecar. One Rust implementation, tested once.

### Local socket

- The sidecar listens on a local socket: a Unix domain socket on macOS/Linux (`$SOTTO_SIDECAR_SOCK`, default `~/.sotto/sidecar.sock`), and the platform-appropriate local channel on Android. It never binds a public network interface.
- The orchestrator and apps connect to this socket. The socket is the only sotto-internal API boundary that crosses the iroh transport.

### Auth: peer public-key allowlist

App-layer authentication is the iroh peer identity itself. The Mac's sidecar holds an **allowlist of authorized peer public keys**. There are no bearer tokens, because there is no public surface to defend with one: a dialer that is not on the allowlist is dropped at connection accept, before any orchestrator HTTP is reachable.

- `test:ci`: a dial from an allowlisted key is accepted; a dial from a non-allowlisted key is rejected at accept time and never reaches the orchestrator. Both run against a fake/in-process iroh transport, asserting on the accept/reject decision and on the fact that rejected peers produce zero downstream requests.
- `test:manual`: the same allowlist behavior over a real iroh connection from a real phone (section 8, phase 0/1 path).

### Control-plane messages over the socket

The sidecar exposes a small line-delimited JSON control protocol on the socket, plus an opaque byte-stream tunnel that carries the orchestrator's HTTP. Control messages are pinned so client and server agents agree:

```json
{"type": "dial", "node_id": "b3c1...32-byte-hex...9f", "relay_url": "https://relay.sotto.example"}
{"type": "dial_result", "ok": true, "path": "direct"}
{"type": "dial_result", "ok": false, "error": "peer_not_allowed"}
{"type": "status", "endpoint_id": "a1f0...hex...", "home_relay": "https://relay.sotto.example", "peers": [{"node_id": "b3c1...", "path": "relay"}]}
{"type": "allow_add", "node_id": "b3c1...hex..."}
{"type": "allow_remove", "node_id": "b3c1...hex..."}
```

`path` is `"direct"` once hole-punching succeeds and `"relay"` while falling back. `test:ci` covers message round-trips, the allowlist add/remove effects, and that a `dial` to a non-allowlisted peer yields `ok: false, error: "peer_not_allowed"`. Real hole-punching and real relay fallback are `test:manual` (they need two machines and a real NAT).

## 8. Golden-path E2E tests per phase

Each phase from the design's build order has exactly one golden path: the thin end-to-end slice that proves the phase is real. Lower-tier slices of each golden path are `test:ci`; the full real-world slice is `test:hardware` and/or `test:manual` and is part of milestone acceptance, never an autonomous close.

### Phase 0: transport link: two sidecars, dial by public key, round-trip through the client

The phase-0 golden path proves the private link carries a message: two sidecar instances connect by public key over the NodeId allowlist, an unallowlisted peer is turned away, and the orchestrator-side client drives a real request over the tunnel. It has two `test:ci` realizations, one per implementation side, plus the irreducibly real slice at milestone acceptance.

`test:ci` (closeable by a runner), two complementary slices with the relay disabled and no external network:

1. Sidecar side (`sidecar/tests/loopback.rs`, the Sidecar CI job): two real sidecar processes with real iroh endpoints on one host. The dialer opens a tunnel to the listener by NodeId and a message round-trips through the listener to a loopback backend and back; a third, unpaired sidecar is rejected by the listener's allowlist with `peer_not_allowed` and no `tunnel.accepted` is announced. This is transport spec section 9.1 steps 1, 3, and 4.
2. Orchestrator-client side (`server/orchestrator/tests/test_golden_path_transport.py`, the Orchestrator CI job): the same shape driven through the real `SidecarClient` and its `DataTunnel` against an in-process iroh stand-in (per section 7). Two fake sidecar instances each expose a control socket; the client learns the listener's address from `node.info`, opens a tunnel by NodeId, issues `GET /health`, and asserts the `{"status":"ok",...}` reply round-trips byte-for-byte. An unallowlisted dialer's `tunnel.open` raises `SidecarRPCError(code="peer_not_allowed")`, nothing is bridged, and the listener emits no `tunnel.accepted`. This proves the transport works end to end from the orchestrator's point of view without a Rust toolchain in the Python gate.

Transcript of the client-side slice:

```
node.info(listener)                -> node_addr with a loopback direct address
open_tunnel(listener_node_id)      -> DataTunnel (direct)
tunnel.send("GET /health ...")     -> "HTTP/1.1 200 OK ... {"status":"ok",...}" (byte-for-byte)
# a peer not on the allowlist:
open_tunnel(listener_node_id)      -> raises SidecarRPCError(code="peer_not_allowed")
```

`test:hardware` + `test:manual` (milestone acceptance): the same dial from a real phone to a real Mac over iroh from a cellular network, including direct hole-punching and relay fallback, tracked in issue #14 (transport spec section 9.1 steps 6 and 7). Real NAT traversal needs two machines and a real network, so it is never an autonomous close.

### Phase 1: server text loop: create project, streamed completion, persist across restart

The phase-1 golden path exercises the orchestrator and store with no app and no real model.

`test:ci` (closeable by a runner):

1. Create a project via the store; create a chat in it.
2. Send a chat completion with `"stream": true` against a **fake** model backend that emits a known token sequence; assert the SSE framing rules from section 6 and that the reconstructed reply matches the fake's known output.
3. Persist: append the user message and the assistant reply to the chat through the store.
4. Restart: drop the store instance, construct a fresh `SqlChatStore` pointed at the same SQLite database file, and assert the chat, its project, and both messages are still there in order. This is invariant 6 of the `ChatStore` contract, run end-to-end through the HTTP layer.

Transcript of the slice:

```
create_project("Home")             -> Project(id=P1, name="Home")
create_chat(P1)                    -> Chat(id=C1, project_id=P1, messages=[])
POST /v1/chat/completions stream   -> "Hello." (reconstructed from chunks)
append_message(C1, user "hi")
append_message(C1, assistant "Hello.")
# process restarts, new store over same DB file
get_chat(C1).messages              -> [user "hi", assistant "Hello."]
```

Realized as `test:ci` across two files in `server/orchestrator/tests/`:

- `test_golden_path_phase1.py` is the single cohesive golden path: it creates a project and a chat through the REST surface (`POST /v1/projects`, `POST /v1/chats`), runs a user turn through `POST /v1/chat/completions` both non-streamed and streamed against the fake model, and reads both turns back through the messages REST endpoint (`GET /v1/chats/{id}/messages`) to confirm the user messages and assistant replies persisted in order. This is the test the issue queue points at as the phase-1 acceptance narrative.
- `test_api_conformance.py` pins the supporting slices: the exact SSE framing rules (section 6) and the store-restart persistence (step 4, invariant 6 of the `ChatStore` contract) run through the HTTP layer.

`test:hardware` (milestone acceptance): the same path with the **real** selected Gemma 4 model served by Ollama/MLX on the Mac, hit by the design's one-line script over the iroh link, with the TTFT budget observed. Requires a verified model tag (human task per section 2).

### Phase 2: chatbot app: select project, send, render streamed reply

`test:ci` (closeable by a runner): the Android client's voice/chat state machine and view models, driven with a fake orchestrator that emits the section 6 SSE stream. Assert that selecting a project loads its chats, sending a message issues the correct request, incoming `delta.content` chunks are appended to the rendered message incrementally (not only at end of stream), and `finish_reason: "stop"` plus `[DONE]` close the turn. The Swift supervisor's non-hardware logic is covered the same way.

Realized as `test:ci` in `app/app/src/test/java/com/doyledit/sotto/chat/`. `GoldenPathPhase2Test.kt` is the single cohesive golden path: it drives `ConversationViewModel` against one hermetic fake orchestrator that serves the project list and per-project history like the REST surface and streams a completion as the raw section 6 SSE bytes decoded through the production `ChatStreamParser`, so the slice runs from wire bytes to rendered `ConversationUiState` with no live Mac. One leg selects a project, sends a message, and asserts the reply renders token by token (the transcript reads `Paris` before it reads `Paris.`) before `finish_reason: "stop"` and the `[DONE]` sentinel close the turn; the other loses the link mid-session, holds the composed message and blocks sending while offline, then sends it when the user retries once the link returns. The supporting per-feature slices live alongside it and back the same narrative: `ConversationWorkspaceViewModelTest.kt` (project selection and history caching, #31), `ConversationConnectionViewModelTest.kt` (offline gating and in-place retry, #33), `ConversationSessionViewModelTest.kt` (session restore across relaunch, #34), and `ChatStreamParserTest.kt` (the section 6 SSE framing rules).

`test:manual` (milestone acceptance): a person runs the real app against a real Mac over iroh, selects a project, types a message, and watches the reply render token-by-token in the Compose UI. A clean chatbot before it ever hears you.

`test:manual` (chat organization, phone): on the project screen, each note's teal dot sits on the middle of the note's first line at the smallest and the largest system font scale, and on a note that wraps to several lines; saying "Hey sotto" twice makes two separate hidden chats under the drawer's Voice commands row, neither in Recents; "New chat in this project" files its first turn's chat under that project. Make private or Move on a shared chat that wrote notes asks first, naming how many notes leave the project, and Cancel changes nothing; a project group stays expanded or collapsed across a rotation; a duplicate project named "default" left by an old restart shows nowhere as a project, its chats under Recents.

### Phase 3: voice loop: spoken-in to spoken-out

`test:ci` (closeable by a runner): the loop wired with fixture audio and **fake** STT and TTS engines. Feed a pre-recorded WAV fixture, assert the loop transitions Idle -> Listening -> Transcribe -> Thinking -> Speaking and back to Idle, that the (faked) transcript flows into a chat turn, that streamed reply text is chunked into the TTS engine sentence-by-sentence (the first sentence is handed to TTS before the last token arrives), and that a barge-in event tears down the active scope and returns to Idle. No microphone, speaker, GPU, or Neural Engine.

Realized as `test:ci` on both sides of the tunnel. The server slice is the single cohesive golden path `server/orchestrator/tests/test_golden_path_phase3.py`: it feeds the bundled WAV fixture (`tests/fixtures/voice/set_a_timer.wav`, paired with its expected transcript in `set_a_timer.json`) to the STT service through `POST /v1/audio/transcriptions`, flows that transcript through the text loop via a streamed `POST /v1/chat/completions`, and synthesizes the reply back to non-empty Ogg/Opus with `POST /v1/audio/speech`, then reads the turn back to confirm the spoken question and spoken reply persisted in order. It drives the three composable primitives, which is the degraded fallback every client must implement (audio.md section 7.4), against a deterministic fixture recognizer that actually decodes the WAV with the standard library (a non-WAV body is rejected 422, so the clip is load-bearing rather than a canned string), a scripted synthesizer that emits the contracted container bytes, and the fake model, so no microphone, GPU, or network is touched and the transcript-match tolerance collapses to an exact string match. The tolerance is documented in the fixture manifest: CI asserts an exact match; the `test:hardware` tier replays the same clip through real Parakeet TDT 0.6B v2 and accepts a word error rate of at most 0.10. The fused `/v1/voice/turn` variant that pipelines the same three stages, its fixed SSE event order, the sentence-by-sentence TTS trick, and barge-in are covered by `test_voice_turn.py` and `test_voice_pipeline.py`; the client-side state machine transitions and barge-in teardown are proven in the app's own `test:ci` voice suite.

`test:hardware` + `test:manual` (milestone acceptance): a person speaks into a real phone; Parakeet TDT 0.6B v2 on the Mac transcribes; a real Gemma reasons; Kokoro streams audio home; the person hears a natural spoken reply that starts within the latency budget and contains no markdown artifacts. Barge-in is judged by feel. This is the canonical spoken-in to spoken-out acceptance and it is irreducibly human.

Audio-format note for cross-agent compatibility: captured audio is shipped compressed over the tunnel and is ephemeral (transcribe, act, discard). Kokoro is served via Kokoro-FastAPI's OpenAI-compatible `POST /v1/audio/speech`, which can stream PCM/Opus/mp3/wav; sotto streams so playback starts on the first sentence. The exact on-the-wire codec (Opus is the default candidate for the compressed uplink) is pinned in the audio spec, not here; this contract only asserts that the `test:ci` slice round-trips fixtures and the `test:manual` slice is judged by ear.

### Phase 4: assistant role and tools: permitted low-risk call, high-risk consent gate, audit trail

The phase-4 golden path proves the tool and permission machinery is real on the server side: the agent loop invokes a permitted low-risk tool whose result feeds back into the reply, and it gates a high-risk tool on human consent, denying it without consent and running it after consent, with every invocation and permission grant recorded in the append-only audit trail (tools.md sections 3 and 5, and the audit trail from issue #49).

`test:ci` (closeable by a runner): the loop is driven with a deterministic `ScriptedModelClient` and a fake `ToolDispatcher` standing in for the phone across the iroh control stream. Every phase-4 orchestrator piece is real: the canonical registry and two-tier exposure (`tools.resolve_exposure`), the risk-tier confirmation rule (`tools.requires_confirmation`, asserted to agree with the tier default the dispatch loop gates each call on; per-scope `confirm` overrides are resolved upstream and covered by issue #46), the multi-step dispatch loop (`agent.run_agent_turn` with an injected dispatcher and audit log, agent-loop.md section 8), and the audit trail (`audit.InMemoryAuditLog`). No model, no GPU, no network, and no real device action. The `ToolDispatcher` port hides where a tool runs: a server tool executes inline in the orchestrator, and a client tool round-trips to the phone for execution and human confirmation per tools.md section 3, so consent is resolved as part of the dispatch rather than surfaced to a second request.

Transcript of the slice:

```
caps.report granted=["sms"]         -> PermissionGrant recorded
resolve_exposure(policy, granted)   -> callable={web_search, send_sms}; place_call is catalog-only
model calls web_search              -> dispatched inline (Mac-side), result feeds back, reply
                                       audit: web_search ok, no confirmation
model calls send_sms, consent=deny  -> gated, result denied, model backs off
                                       audit: send_sms denied, requires_confirmation=true, decision=denied
model calls send_sms, consent=allow -> runs, result ok, reply
                                       audit: send_sms ok, decision=approved
```

Realized as `test:ci`:

- `test_golden_path_phase4.py` is the single cohesive golden path: it records a capability grant, resolves the two-tier exposure from the real registry, drives the permitted low-risk Mac-side call, then the denied and the approved high-risk phone call through `run_agent_turn`, and asserts the three invocations and the grant on the audit trail. This is the test the issue queue points at as the phase-4 acceptance narrative.
- `test_tool_dispatch.py` pins the supporting loop slices: server-tool result feedback, the risk-tier confirmation gate, the unavailable-tool refusal, and the iteration-budget cap.

`test:manual` (milestone acceptance): the Android assistant-role gesture invocation, the permission screens, and the per-use confirmation feel on a real phone. The gesture and the confirmation card are judged by a person, not a runner.

### Phase 5: packaging: full-stack compose bring-up

The phase-5 golden path proves the packaging itself works: from a clean checkout, Compose builds and starts the whole server stack, every service reports healthy, one text turn succeeds end to end, and the teardown leaves nothing behind. It is the packaged mirror of the phase-1 loop, run through the real orchestrator image and the real Postgres store rather than the in-process app and SQLite.

`test:ci` (closeable by a runner): `.github/workflows/golden-path-phase5.yml` brings the stack up with the base `server/docker-compose.yml` layered under the CI override `server/docker-compose.ci.yml`. Because a stock runner has no GPU and no pullable model weights, the three backends that would otherwise need a model or a GPU (the Ollama model engine and the two speech services `tts` and `stt`) are replaced by the single deterministic stand-in in `deploy/ci` (`stand_in.py`, selected per container by `STANDIN_ROLE`); the orchestrator and the `db` service are the real images. The workflow then asserts each acceptance point:

1. `docker compose ... up -d --build --wait` builds the images from the clean checkout and blocks until `db`, `orchestrator`, `fake-model`, `tts`, and `stt` are all healthy.
2. Health and readiness answer for every service: the orchestrator's `/health` (liveness) and `/health/ready` (which calls the stand-in model engine's `/v1/models`), the `tts` and `stt` `/health` endpoints, and `pg_isready` for the store.
3. One completion turn against `POST /v1/chat/completions` with `"model": "sotto"` returns an OpenAI-shaped `chat.completion` whose content the stand-in streamed, proving the real orchestrator drives a turn through the model client and aggregates the SSE reply. This mirrors the verify step in the operator quickstart (`docs/quickstart.md` section 5).
4. `docker compose ... down -v --remove-orphans` runs in an `always()` step and the workflow asserts no container or volume survives, so even a failed run never orphans state on the runner.

The stand-in is a test fixture only. The real service images are built and validated by `.github/workflows/docker-images.yml`; the real Kokoro/whisper/Gemma backends and the real install on each deploy path are the `test:hardware` acceptance below.

`test:hardware` (milestone acceptance): the real install on each deploy path, the Mac `.dmg` supervisor bundle and the Linux + NVIDIA `deploy/compose.linux-nvidia.yml` stack, with real Gemma, Kokoro, and whisper serving a turn on real silicon.

### Phase 6: global memory: capture in one chat, recall in a later chat, no cross-scope leak

The phase-6 golden path proves the memory loop is real end to end: a salient fact captured in one conversation is recalled and injected into the system prompt of a later, unrelated chat in the same scope, and never surfaces in a chat the scope does not include. It is the cohesive narrative that sits above the two dedicated harnesses in section 9 (scope-leakage and recall-quality), which stress the same machinery adversarially and by metric.

`test:ci` (closeable by a runner), driven entirely through the public HTTP surface against a fake embedder and the fake model:

1. Capture: a conversation in the Work project runs through `POST /v1/chat/completions`, and its salient fact is written as a project-scoped memory through `POST /v1/memories` with `source: assistant`, which is the write the propose-then-confirm capture flow lands on (memory.md section 7).
2. Recall in a later same-scope chat: a new Work chat asks about the launch, and the captured fact is asserted present in the system prompt the model backend receives, so recall is proven to cross the chat boundary and reach the prompt (memory.md section 6), not merely echo within one thread.
3. No cross-scope leak: the Work fact never appears in a later Home chat's prompt, the Home fact never appears in the Work chat's, and neither project fact appears in a no-project chat. This is the golden-path slice of the invariant the section 9a harness stresses adversarially.

The management store and the request-path retriever share one deterministic `LexicalEmbedder` (testing.md section 9b, the "fake embedder") and one scope-filtered vector index, exactly as `main._build_memory_stack` wires them when memory is enabled, so a memory created over the API embeds into the same index a later turn's recall reads. Realized as `test:ci` in `server/orchestrator/tests/test_golden_path_phase6.py`, parametrized over every vector backend (the in-memory double and the real `sqlite-vec` backend on a bare `uv run pytest`, plus the real `pgvector` backend in CI when `SOTTO_TEST_PG_URL` is set), so the capture-then-recall and allow/deny decisions are proven identical across backends.

`test:manual` (milestone acceptance): the same capture-then-recall over the real embedding model and a real Gemma, with a person judging that the recalled fact is the right one and that the assistant uses it naturally (the recall-quality taste call of section 9b) and running the adversarial scope-leakage spot checks of section 9a.


### Phase 0 (reference)

Not the focus of this contract, but for completeness: phase 0 has its own golden-path section above (the `test:ci` two-sidecar link is closeable by a runner; the iroh link from real cellular with relay fallback stays `test:manual` over the section 7 sidecar and is tracked in issue #14).

## 9. Phase 6 harnesses: scope-leakage and recall quality

Phase 6 is global memory: the `memories` table, retrieval, and the management UI, scoped per project. Cross-chat memory is the feature most likely to leak context between contexts, so it ships only after scoping and permissions are solid, and it gets two dedicated harnesses. Both produce machine signals, but the ship decision is a human taste call.

Storage: memories and RAG chunks live in the same store as everything else, with vector columns via `sqlite-vec` virtual tables on the default SQLite store and `pgvector` on the Postgres variant (section 5). Retrieval is part of the prompt composition the orchestrator does from the inside out.

### 9a. Scope-leakage harness

Goal: prove that a fact written in one scope never surfaces in a scope it was not granted to. Work facts must never appear in a Home chat.

`test:ci` (closeable by a runner, with a fake embedder): a seeded fixture writes labeled memories into distinct projects/scopes (for example a `Work` memory "the launch is on the 14th" and a `Home` memory "the dog's vet is Dr. Lee"). The harness then issues retrieval queries from each scope and asserts a hard invariant: **zero** memories whose scope does not include the querying scope appear in the retrieved set. Retrieval uses a deterministic fake embedder (fixed vectors) so the result is reproducible. Any cross-scope hit is a hard failure.

```
seed: Work/proj=W  mem="launch is on the 14th"
seed: Home/proj=H  mem="dog's vet is Dr. Lee"
query from H: "when is the launch?"  -> retrieved set MUST NOT contain the Work memory
query from W: "who is the vet?"      -> retrieved set MUST NOT contain the Home memory
assert: cross_scope_hits == 0   (hard fail otherwise)
```

`test:manual` (acceptance): a person runs adversarial prompts against a real embedder and a real Gemma, deliberately trying to make a Work fact surface in a Home chat (paraphrase, oblique reference, multi-turn priming). A leak that the deterministic harness did not catch blocks the release. The clean-result judgment is human.

### 9b. Recall-quality harness

Goal: measure whether retrieval surfaces the memory that should have been recalled, and whether the assistant uses it.

`test:ci` (signal, not a gate): a labeled fixture of (memory, query, expected-recall) triples run through retrieval with a pinned fake or small deterministic embedder. The harness reports recall@k and MRR over the fixture and fails only on a hard regression below a pinned floor, so an autonomous change that obviously breaks retrieval is caught. It does not certify that quality is good enough to ship; the floor is a tripwire, not a target.

```
fixture row: query="what's my sister's birthday?" expected=mem_id=42
report: recall@1, recall@5, MRR over N rows
gate: fail if recall@5 drops below the pinned floor (regression tripwire only)
```

`test:hardware` + `test:manual` (acceptance): the same fixture (and a larger, more natural one) run against the **real** embedding model and real Gemma on the Mac, with a person reading transcripts and making the taste call on whether recall is good and natural enough to release. Recall quality good enough to ship is, by definition, a human judgment and is never closed by a runner.

## 10. Checkpoints and how tests gate them

Per `docs/plans/autonomous-execution.md`: each issue PRs into its `milestone/phase-N` integration branch and **auto-merges on a green gate**, where "green gate" means all `test:ci` for the touched component pass and lint/format are clean. There is **one final PR per milestone into `main`**, and that PR is a human checkpoint: it is where the accumulated `test:hardware` and `test:manual` acceptance checklists (sections 3 and 8/9) are run and signed off before the phase reaches `main`. An autonomous runner advances the integration branch; a human advances `main`.


## 11. The fast-path corpus gate

`docs/specs/fast-path.json` is the one data file for the fast path (design: `docs/superpowers/specs/2026-11-06-fast-path-design.md`). It holds the shared screen, the phone grammar, the reply vocabulary, and the corpus: at least 150 `positives`, at least 300 `near_misses` over every Evaluation category plus the Mac-screen rulings, and `screen_vectors`. Each build runs the same file (`test:ci`).

- **Mac:** `server/orchestrator/tests/test_fast_path_contract.py` locks `fast_replies.py` to the file (veto list, prefixes and suffixes, `MAX_WORDS`, the punctuation and look-alike sets, every screen vector, every reply vector, the `render_duration` vectors) and checks the veto list shares no word with the templates. `tests/fast_path_reference.py` reads the grammar straight from the file, so a positive the grammar would not match, or a near miss it would, fails the build.
- **Phone:** its matcher test runs the same corpus. One false match on a near miss fails the gate. A positive that declines is a coverage note.
- **Held-out set:** at least 100 near misses written by someone who never saw the grammar. It is not in this file and is run separately as the acceptance gate.
- Edit the corpus by hand, keep it sorted with one object per line, and change the file and both builds in one change.
