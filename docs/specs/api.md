# sotto Contract Spec: OpenAI-compatible HTTP API

> Status: living contract. This document is the single source of truth for the wire shape of `POST /v1/chat/completions`. It will change as the orchestrator grows. When this file and `docs/index.html` disagree on intent, the design page wins and this file must be corrected. When this file and the code under `server/orchestrator/` disagree on the wire shape, this file wins and the code must be corrected.

## 1. Purpose and audience

This spec defines the HTTP contract that every sotto client (the Kotlin phone app, the Swift mac-app, scripts, and stock OpenAI SDK clients) uses to talk to the Python orchestrator. It is written to be concrete enough that two independent agents, one implementing the server and one implementing a client, produce byte-compatible code without further coordination.

The contract is deliberately a strict subset of the OpenAI Chat Completions API plus a small, optional, backward-compatible set of sotto extensions. A client built against the stock OpenAI SDK, pointed at a sotto base URL, MUST work for both non-streamed and streamed chat completions without modification. sotto-specific behavior (project and chat routing) MUST be reachable through mechanisms the stock SDK already exposes (`extra_headers`, `extra_body`, and the `model` field).

This document covers only the HTTP surface. The iroh transport, the sidecar daemon, the `ChatStore` persistence contract, and the agent loop are referenced where they touch the wire but are specified in their own documents.

## 2. Relationship to existing code

The current implementation lives in `server/orchestrator/src/orchestrator/`:

- `schemas.py` defines `ChatMessage`, `ChatCompletionRequest`, `ChatCompletionChoice`, `Usage`, and `ChatCompletionResponse`. This spec extends those models. The extensions are additive and optional, so existing fields keep their meaning.
- `main.py` serves `GET /health` and `POST /v1/chat/completions` (a non-streamed echo stub).
- `agent.py` is the agent-loop placeholder that produces the reply text and, eventually, the token stream.
- `store.py` is the `ChatStore` interface that owns projects, chats, and messages.

Two existing behaviors are knowingly non-conformant with this contract and MUST be migrated when this contract is implemented:

1. Errors are currently returned as FastAPI's default `{"detail": "..."}`. This contract requires the OpenAI error envelope (section 9). The assertion `response.json()["detail"] == "messages must not be empty"` in `server/orchestrator/tests/test_chat.py` must be updated accordingly.
2. `stream` is accepted but ignored. This contract requires a real SSE stream when `stream` is `true` (section 8).

## 3. Transport context (how HTTP rides iroh)

Clients do not open a public socket to the Mac. The wire is plain HTTP/1.1 carried inside an end-to-end-encrypted iroh QUIC bidirectional stream. The binding is a small Rust sidecar daemon, one implementation shared by all three runtimes (Python orchestrator, Kotlin app, Swift mac-app), each talking to the sidecar over a local socket. There is no per-language iroh FFI.

The relevant facts for an HTTP implementer:

- On the Mac, the orchestrator listens on loopback only (`127.0.0.1:8000` today). The sidecar accepts iroh connections, terminates QUIC, and proxies the bytes to and from that loopback HTTP listener.
- On the client, the sidecar exposes a loopback HTTP listener that forwards to the Mac's orchestrator over the iroh link. A stock OpenAI SDK therefore uses a base URL like `http://127.0.0.1:<local-sidecar-port>/v1`.
- The iroh connection is dialed by the Mac's public key, with a self-hostable relay used only as fallback for hole-punching. No bearer token is required or checked.
- The sidecar pair negotiates a fixed ALPN, `sotto/http/1`, so sotto traffic is distinguishable from other iroh protocols on the same node.

### 3.1 Authentication is the peer identity

App-layer auth is the iroh peer public key. The Mac holds an allowlist of authorized peer public keys. A connection from a key not on the allowlist is refused at the iroh layer before any HTTP byte is read, so the HTTP layer never sees unauthorized requests and needs no bearer token, API key, or session cookie.

Consequences for the HTTP contract:

- The server MUST NOT require an `Authorization` header and MUST NOT return `401`/`403` for a missing or malformed one.
- Because some SDKs (including the OpenAI Python SDK) refuse to construct a client without an API key, clients SHOULD send a fixed placeholder such as `Authorization: Bearer sotto-local`. The server MUST ignore the value entirely.
- Authorization failures are connection-level (iroh) events, not HTTP responses. An HTTP request that reaches the orchestrator is, by construction, from a trusted peer.

## 4. Endpoint summary

| Method | Path | Purpose |
| --- | --- | --- |
| `GET` | `/health` | Liveness and version probe. Returns `{"status": "ok", "version": "<semver>"}`. |
| `GET` | `/health/ready` | Readiness probe: can a turn be served. `200` `{"status": "ready", "stt_available": <bool>}` when the model backend answers. `stt_available` is true when the Mac recognizer is configured for streaming (`SOTTO_STT_STREAM`) and its `GET /health` answers `200` (model loaded), probed with a 1 s bound and no audio; the phone opens a Mac transcription upload only when it is true (`audio.md` section 12). Once a pin of the model in use has started (the startup pin, or a switch), the body also carries `"model": {"name": "<tag>", "state": "loading" \| "loaded" \| "failed", "ready": <bool>, "code": "<code>"}`, where `ready` is true only for `loaded` and `code` is present only for `failed`. `code` is one of a fixed set: `timeout` (still loading when the five-minute bound ran out), `not_pulled` (the engine does not have the tag), `not_resident` (the engine accepted the pin but did not keep the model loaded, for example an `*-mlx` tag on an Ollama without the MLX engine), `unreachable` (the engine could not be reached), or `error` (anything else). This route is peer-exempt, so it never carries an exception's text, which can name the engine's URL or other internals; the full reason is logged by the server at warning level. A model that is loading or failed to load does not make this a `503`: the backend can serve, and loads the model on demand. `503` `orchestrator_locked` while locked, and `503` `model_backend_unavailable` when the backend does not answer (section 9). |
| `POST` | `/v1/chat/completions` | Chat completion. Non-streamed (`stream` omitted or `false`) or streamed (`stream: true`). |
| `GET` | `/v1/models` | Model management: installed models with their verdicts, the model in use, the recommended model, and the resident set (section 6.1). |
| `POST` | `/v1/models/active` | Pick and pin the model every turn runs on (section 6.1). |
| `POST` | `/v1/models/pull` | Download a model, streaming newline-delimited progress (section 6.1). |
| `GET` | `/v1/tools` | The tool catalog: every tool this build can run, without enablement (tools.md 4.5). |
| `GET` | `/v1/tools/policy` | Each tool's stored row and effective enablement at `scope=global` or `scope=project&scope_id=<id>` (tools.md 4.4); `effective` is false for every tool while tool dispatch is off. |
| `PUT` | `/v1/tools/policy` | Write one tool toggle (tools.md 4.4). With phone sync configured, a global or project write goes through the sync change log stamped with the Mac's endpoint id, and answers `503` `sync_starting` (nothing written) while the sidecar has not reported that id within 5 s; a chat-scope write, and any write without sync, goes straight to the policy store. |

The management surface for projects, chats, messages, and project notes is specified in `data-and-rest.md` section 4. Two parts of it matter to a turn here. A chat carries its organization state alongside its id and title: `origin` (`app`, or `wake` for a chat the "Hey sotto" overlay started), `hidden` (a voice chat kept out of the chat list until it is promoted), `pinned`, `shared` (the chat feeds its project's notes), `last_activity_at` (the chat list's sort key), and `user_turns`; `PATCH /v1/chats/{id}` pins, keeps, shares, and moves a chat, and naming the default project (the one whose `is_default` is true) moves a chat out of its project. And notes are a project resource: `GET /v1/projects/{id}/notes` lists a project's notes with the size of the notes block every chat in the project will carry (`tokens_used` against a 600-token `token_cap`), and `PATCH` / `DELETE /v1/notes/{id}` let the owner edit or remove one. A chat keeps the block its notes session started with, so a note written mid-session does not change an open chat's system message; a session ends after 30 minutes with no turn in the chat (agent-loop.md section 7). `POST /v1/chats/{id}/warm` asks the Mac to warm a chat's prompt when the owner opens it (`202`, no body).

All request and response bodies are UTF-8 JSON unless the response is an SSE stream (section 8). The base path is `/v1` to mirror OpenAI.

## 5. Request: `POST /v1/chat/completions`

### 5.1 Body fields

| Field | Type | Required | Default | Notes |
| --- | --- | --- | --- | --- |
| `model` | string | yes | none | Always `"sotto"`. See section 6. |
| `messages` | array of message objects | yes | none | Non-empty. See 5.2. |
| `stream` | boolean | no | `false` | `true` selects the SSE response (section 8). |
| `stream_options` | object | no | null | `{"include_usage": boolean}`. See 8.5. |
| `temperature` | number | no | backend default | `0.0`–`2.0`. Forwarded to the backend; out-of-range values are clamped, not rejected. |
| `top_p` | number | no | backend default | `0.0`–`1.0`. Forwarded to the backend. |
| `max_tokens` | integer | no | backend default | Upper bound on generated tokens. |
| `stop` | string or array of strings | no | null | Up to 4 stop sequences. |
| `project_id` | string | no | null | sotto extension. See section 7. |
| `chat_id` | string | no | null | sotto extension. See section 7. |
| `store` | boolean | no | `true` | Whether the turn is recorded in the `ChatStore`. `false` is the stateless completion. See 7.5. |

The server MUST accept and silently ignore unknown body fields it does not implement (for example `presence_penalty`, `frequency_penalty`, `seed`, `tools`, `n`, `user`). This keeps stock SDK clients working as the backend grows. The server MUST NOT reject a request solely because it carries an unrecognized OpenAI field. `n > 1` is not supported; if sent, the server treats it as `1` and returns a single choice.

### 5.2 Message object

```json
{ "role": "system" | "user" | "assistant", "content": "string" }
```

`content` is a plain string in this version. (The OpenAI array-of-parts content form is not yet supported; if sent, the server MAY reject with `invalid_request_error` or concatenate text parts. The chosen behavior is recorded here once implemented; until then, send string content.) `role` is one of `system`, `user`, `assistant`. The conversation is provided in chronological order, oldest first.

## 6. Model selection

sotto runs one server model (#418). A client does not choose it per request: the request `model` field names the service, and the server runs the turn on the model selected in section 6.1.

- The request `model` MUST be the string `"sotto"`. Any other value (an old tier alias, a backend tag, an empty string) MUST return `404` with an `error.code` of `model_not_found` (section 9). The check runs before any chat is created, so a rejected request leaves no orphan chat.
- The response `model` field reports the backend tag that served the turn (for example `gemma4:26b-mlx`), in the non-streamed body and in every SSE chunk, so a client can show which model answered. The server reads the selection once per turn, so every chunk of one reply names the same tag even if the selection changes mid-turn.
- The response carries no `system_fingerprint`.
- The phone's on-device model (`gemma4:e4b`) is not served by the orchestrator. The app runs it locally when the link is down and labels a reply it answered itself.

### 6.1 Model management (pick, pin, download)

The apps manage the one server model directly (#226, #418): pick the model every turn uses, keep it **pinned resident** on the Mac (so a turn never pays a cold model load), and **download** new models. This is sotto's own management surface, distinct from OpenAI's model-list shape.

The model in use resolves in this order, on every turn:

1. the model picked in an app, persisted in the preferences file (`SOTTO_MODEL_PREFS_FILE`, config-and-secrets.md);
2. else `SOTTO_MODEL`;
3. else the recommended model named in the packaged evaluation data (`eval/comparison/v1/comparison.json`).

A tag with no `:` in its last `/`-separated segment is spelled `<name>:latest`, the way Ollama lists it, so the model in use always matches its row in the installed listing.

`GET /v1/models` returns:

```json
{
  "models": [
    {
      "name": "gemma4:31b-mlx",
      "size": 19000000000,
      "modified_at": "2026-10-01T00:00:00Z",
      "evaluation": { "verdict": "recommended", "summary": "Recommended" }
    },
    {
      "name": "qwen3:8b",
      "size": 5200000000,
      "modified_at": "2026-10-02T00:00:00Z",
      "evaluation": null
    }
  ],
  "active": "gemma4:31b-mlx",
  "recommended": "gemma4:31b-mlx",
  "evaluations_url": "https://sotto.doyled-it.com/evaluations.html",
  "loaded": [
    { "name": "gemma4:31b-mlx", "size_vram": 20000000000, "expires_at": "2318-01-01T00:00:00Z" }
  ]
}
```

- `models` is every installed model that can chat. A model the backend lists without the `completion` capability (an embedding model, such as the one memory recall uses) is left out, since it cannot answer a turn; a model whose capabilities the backend does not report is listed. `size` and `modified_at` are null when the backend omits them.
- `evaluation` is the model's verdict against the recommended model, or null when it has not been evaluated. `verdict` is one of `recommended`, `comparable`, `above`, `weaker`, `not_fit_safety`, `not_fit_latency`, and `summary` is the sentence to show for it, built on the server. A client renders `summary` as sent and never rebuilds it. The verdict comes from the model's newest complete evaluation run on this Mac when there is one (a local run wins), else from its row in the packaged comparison. Local reports are kept in an `evaluations/` directory beside the preferences file.
- `active` is the model every turn runs on, resolved as above. It is never null, and it need not be installed.
- `recommended` is the recommended model's tag, and `evaluations_url` is where the full model comparison is published.
- `loaded` is the resident set (a pinned model's `expires_at` is far-future).

The shape is deliberately NOT OpenAI's `{"object": "list", "data": [...]}`, since it carries the selection, the verdicts and the residency the picker needs.

`POST /v1/models/active` with `{ "model": "<tag>" }` sets the model in use. The tag is **pinned first** (loaded resident, residency verified) and only then persisted, so a bad tag fails before the switch takes effect. Once the new model is resident and saved, the switch returns, and the previous model in use is unloaded in the background (an Ollama generate with `keep_alive: 0`) so the two are never both held in memory; a failed unload is logged and never fails the switch. The unload waits until no turn is still running on the previous model, since every model request of a turn (each tool-loop step, the voice reply, the memory capture) goes to the model the turn started on, and unloading it mid-turn would only make the turn's next request load it again. That wait is bounded by `_CLEANUP_TIMEOUT_S` (five minutes); past it the model is unloaded anyway and each late turn is logged as it ends. Just before the unload the orchestrator checks again that the previous model is not the model in use, so a switch back to it in the meantime keeps it loaded. Ollama keys a loaded model by its weights, not its name, so the unload is skipped when both tags carry the same digest in `/api/tags`, and if the new model is missing from `/api/ps` after an unload it is pinned again. Switches are serialized: a second request waits for the first to finish. A pin that does not finish within five minutes fails the switch with `502` `model_backend_unavailable` and frees the next one; a failed or timed-out pin is followed by a best-effort unload of the requested tag (never the model in use, or a tag sharing its digest), since the backend may still finish loading it. Once the pick is saved the switch has succeeded: the cleanup (the wait, the unload, the residency re-check and any re-pin) runs in the background under its own bound and a failure there is logged, never returned. A bare name is stored and returned as `<name>:latest`. Returns `{ "active": "<tag>" }`. A missing, `null` or blank `model` fails request validation with `422` and changes nothing; there is no way to clear the pick through this route. An installed model that cannot chat (listed without the `completion` capability) returns `400` `model_not_chat_capable` before anything is loaded or saved. An unknown tag returns `404` `model_not_found`; an unreachable backend returns `502` `model_backend_unavailable`. A pick that cannot be saved (the preferences file is not writable) returns `500` `model_prefs_unwritable`: the requested tag is unloaded again, as after a failed pin, and the model in use does not change.

`POST /v1/models/pull` with `{ "model": "<tag>" }` streams `application/x-ndjson`, one backend progress object per line (`{"status", "total", "completed"}` while transferring), so the app renders a progress row and notifies on completion. A backend failure is delivered as a terminal `{"status": "error", ...}` line, not an HTTP error, so a client draining the stream always sees a clean end.

The selected model is pinned on startup too, whatever its source. The startup pin runs in the background, bounded by the same five minutes as a switch, so the server answers `/health` at once rather than after a cold load, and a turn that arrives first is still served (the engine loads the model on demand). While it runs, `GET /health/ready` reports the model as `loading`. A model that will not load, or is still loading when the bound runs out, is a startup warning naming the pull command and a `failed` model state with its fixed failure `code` (the full reason goes only to the server log), not a failure of the server; turns then fail with the backend error until it is pulled. Shutdown cancels a startup pin still running. Pinning uses Ollama's native `/api/*` endpoints (with `keep_alive: -1`); the OpenAI-compatible endpoint ignores `keep_alive` and cannot keep a model warm, so a gateway `base_url` that forwards only `/v1` cannot serve this surface.

## 7. Carrying `project_id` and `chat_id`

A sotto conversation is persisted in the `ChatStore` under a project and a chat. The request must convey which project and chat it belongs to, without breaking stock OpenAI SDK clients that know nothing about these concepts.

Two channels are supported. HTTP headers are canonical.

### 7.1 Canonical channel: HTTP headers

| Header | Meaning |
| --- | --- |
| `X-Sotto-Project-Id` | The owning project id. |
| `X-Sotto-Chat-Id` | The target chat id. |

Headers are canonical because they keep the OpenAI request body pristine (any schema-validating proxy or SDK passes them through untouched), and because the stock OpenAI SDK exposes them directly via `extra_headers`:

```python
client.chat.completions.create(
    model="sotto",
    messages=[...],
    extra_headers={"X-Sotto-Project-Id": "proj_123", "X-Sotto-Chat-Id": "chat_456"},
)
```

### 7.2 Fallback channel: body extension fields

For clients or environments where custom headers are inconvenient, the same values MAY be sent as top-level body fields `project_id` and `chat_id`, reachable from the stock SDK via `extra_body`:

```python
client.chat.completions.create(
    model="sotto",
    messages=[...],
    extra_body={"project_id": "proj_123", "chat_id": "chat_456"},
)
```

### 7.3 Resolution and conflict rules

1. If a header is present, it takes precedence over the corresponding body field.
2. If both a header and a body field are present and they disagree, the server MUST reject with `400 invalid_request_error`, `code` `id_conflict`, naming the field. Silent precedence on a mismatch hides client bugs.
3. If neither is present:
   - `project_id` defaults to the server's configured default project (so a stock client with no sotto awareness still works).
   - `chat_id` absent means "start a new chat." The server creates a chat via `ChatStore.create_chat(project_id)` and MUST return the new id to the client.
4. A `project_id` that does not exist MUST return `404 not_found`, `code` `project_not_found`, including a named project deleted between its lookup and the creation of the turn's new chat. When the request named no project and the default project is deleted in that window, the server resolves the default once more (recreating it) and creates the chat there, rather than answering a 404 about an id the client never sent. A `chat_id` that does not exist (or names a chat in no project) MUST return `404 not_found`, `code` `chat_not_found`. A `chat_id` that exists resolves to the project the chat is in now, even when the request named a different project: the chat wins, because it was moved (`PATCH /v1/chats/{id}` with `project_id`, `data-and-rest.md` 4.8), possibly from another device, while a client still held the old binding. The turn runs in the chat's current project and echoes that project's id (7.4), which the client adopts as its new binding. This holds on the fused voice turn too. A named project that does not exist is still a `404` `project_not_found` when the named chat cannot be resolved; when the chat exists, the chat's project is used even if the named one was deleted since.

### 7.4 Echoing ids back to the client

So the client can persist the binding (especially when the server created a new chat), the server MUST echo the resolved ids:

- Response headers `X-Sotto-Project-Id` and `X-Sotto-Chat-Id` on both the non-streamed JSON response and the streamed SSE response (headers are sent before the first SSE event).
- For non-streamed responses, the same ids are ALSO present in the body as top-level `project_id` and `chat_id` fields, for clients that cannot read response headers.

Stock OpenAI SDK clients ignore the extra response headers and the extra body fields, so this is backward compatible.

The one carve-out is a `store: false` turn that resolved no chat: there is no chat id to echo, so the header is omitted and the body field is null. See 7.5.

### 7.5 Opting out of persistence: `store: false`

Rule 3 above means the default completion is stateful: a request with no `chat_id` creates a chat. That is the right default for every sotto client, because the chat is the conversation the user will scroll back to. It is the wrong default for a caller that only wants an answer (a health probe, a one-shot script, a stock OpenAI SDK client that knows nothing about chats), because every such call would leave behind a chat nobody can reopen.

The `store` request field is the opt-out. It borrows OpenAI's field name because the shape and the intent (a boolean saying "do not retain this turn") line up, but note two deliberate differences: sotto defaults it to **true** where OpenAI defaults to false, and sotto's flag governs the user's own canonical chat record rather than OpenAI's distillation and evals retention. A stock client that sends `store: false` out of habit therefore gets a turn sotto does not record, which is the conservative reading of the same request.

- `store` absent, null, or `true` (the default): section 7.3 applies unchanged. The chat is resolved or created, the user and assistant messages are persisted per `data-and-rest.md` section 6, and the ids are echoed per 7.4. Absent and explicit null mean the same thing, because OpenAI types the field as boolean-or-null and section 5.1 forbids rejecting a request over a legal OpenAI value.
- `store: false`: the turn is **not recorded**. No chat is created, and no message is written, not even when the request named an existing `chat_id`. The turn still runs with the resolved project's instructions, tool policy, and memory scope, because those are read-only context.

Id resolution is otherwise unchanged under `store: false`:

- The project resolves exactly as in 7.3, and `X-Sotto-Project-Id` is echoed as always.
- A supplied `chat_id` is still validated and MUST still return `404 chat_not_found` if it does not exist under the resolved project. A bad id is a client bug whether or not the turn will be written.
- A supplied and valid `chat_id` is echoed back in `X-Sotto-Chat-Id` and in the non-streamed body, as usual.
- When no `chat_id` was supplied, there is nothing to echo: the server MUST omit the `X-Sotto-Chat-Id` response header and MUST report `"chat_id": null` in the non-streamed body. An empty-string id MUST NOT be sent, so a client cannot mistake it for a real chat and pin its cache to it.

Two scope notes:

- A turn with no chat is a **chatless** turn for everything downstream that is keyed by chat. In particular an audited tool invocation from a `store: false` turn is recorded with a null `chat_id` (`tools.md` section 7.1), not with an empty string, so it still shows up under the chatless filter. Auditing is a security record and is not suppressed by `store: false`; the flag governs the conversation record only.
- Resolving the default project may still create that project row on a virgin store, because the default project is created lazily on first use. `store: false` promises no chat and no messages, not a strictly zero-write request.

`store` is scoped to `POST /v1/chat/completions`. The fused `POST /v1/voice/turn` fallback has no equivalent and always resolves a chat; it exists to record a spoken conversation, so there is no stateless case to serve.

sotto's own clients (the Android app and the mac-app) do not send `store: false`; they want the durable record and the echoed id.

### 7.6 Titling a chat on its first turn

The turn that stores a chat's first message titles it: a turn that creates its chat (rule 3 of 7.3: no `chat_id`, and `store` not `false`), or a turn that names an existing chat with no title and no messages yet (a chat made through `POST /v1/chats` without a title; the phone's New chat no longer makes one, it leaves the first turn to create the chat). It titles it so both apps get a readable title from the chat listing with no titling logic of their own (#396). A voice turn is a completion like any other (the phone's voice mode sends `X-Sotto-Voice`), so it is titled the same way.

1. **Stand-in first.** Before the reply starts the chat carries a title (set at creation, or on an existing empty chat by the same conditional write as step 3, expecting no title): the first six words of the newest user message in the request (the one the turn records), with newlines and runs of whitespace collapsed to single spaces, trimmed, and capped at 60 characters. A request with no user text leaves the chat untitled and skips step 2.
2. **Model title after the reply.** Once the reply has been generated and persisted, the server asks the same model the turn ran on for a title of at most five words: a separate, tool-free, low-temperature request with a small output cap and thinking off, given the first message and the start of the reply. The answer is reduced to its first line that is neither blank nor a lead-in ending in a colon ("Here is a title:"), after dropping any `<think>` reasoning block, with any `Title:` label, wrapping quotes, markdown emphasis, list or heading marks, and trailing punctuation removed. An empty answer, reasoning that never closed, an (English) refusal or apology, or an answer over five words or 60 characters is refused.
3. **A rename always wins.** A `PATCH /v1/chats/{id}` (a clear included) that lands while the title is pending is never overwritten. Two guards make that hold. The orchestrator process that set the stand-in keeps an in-memory record of the chats whose model title is pending, from the stand-in write until the turn ends; a successful rename through its `PATCH` route marks the chat, and the title write then skips it, even when the rename set exactly the stand-in's words. The write itself is one conditional write that happens only if the chat's title is still the stand-in (`ChatStore.replace_chat_title`, `data-and-rest.md` section 5), which guards against a writer in another process.
4. **Timing.** The title request runs in the post-reply phase, after the terminal chunk, the optional usage chunk, and any memory-capture artifact, and **before** `[DONE]`; on a non-streamed turn it runs before the response returns. It holds the turn's model lease like the capture does, so a model switch meanwhile defers unloading the model. Running it inside the turn rather than concurrently matters: the model backend serializes requests, so a concurrent title call would slow the reply, and running it before `[DONE]` means a client that re-reads the chat list when the turn ends already sees the model's title.
5. **Best effort, bounded.** The title request is bounded by a timeout of five seconds. A timeout, a backend error, or a refused answer is logged and the stand-in stays; the turn never fails over a title and is never held up past that bound.

Only the first turn titles a chat: a chat that has a title (given at creation or by a rename) or earlier messages is never retitled, and `store: false` titles nothing. Of two first turns racing on one empty chat, only the one whose stand-in write lands titles it.

### 7.7 Voice turns and retries: `X-Sotto-Voice` and `X-Sotto-Turn-Id`

Optional request headers mark a turn the phone's voice mode sends, or ask for reasoning on a typed one. None of them grants anything: tool enablement, confirmation policy, and the peer check are the same with or without them.

| Header | Meaning |
| --- | --- |
| `X-Sotto-Voice` | `1`, `true`, or `yes` when the reply will be spoken. The note on the turn's user message then says the reply will be spoken, so the model answers in plain, brief speech instead of Markdown; the system message is the same either way (agent-loop.md 7.1). |
| `X-Sotto-Turn-Id` | The phone's own id for this turn. The phone sends it on every turn, typed ones included, and a retry of a turn resends the same id (with the same `X-Sotto-Voice`). A client that sends none gets the behavior below for an unkeyed turn. |
| `X-Sotto-Think` | `1`, `true`, or `yes` (case-insensitive, surrounding whitespace ignored) to ask the model to reason on this turn: `think: true` goes on every model round of the turn, and the reasoning appears as a `thinking` activity item. For typed turns only: it is ignored when `X-Sotto-Voice` is also set. A blank value is treated as absent; any other value is a `400` `invalid_request_error` with `code` `invalid_think` and `param` `X-Sotto-Think`, returned before any side effect, on a retried turn as on a fresh one. Absent, the turn sends `think: false`. |

`X-Sotto-Turn-Id` must be 8 to 64 characters, each an ASCII letter, digit, or hyphen (a ULID or a hyphenated UUID fits). A blank or whitespace-only value is treated as absent, as for the routing headers in 7.3. Any other malformed value is a `400` `invalid_request_error` with `code` `invalid_turn_id` and `param` `X-Sotto-Turn-Id`, returned before any side effect: no chat is created and no message is written. A valid value becomes the `turn_id` of every `tool.invoke` the turn dispatches, and of any `turn.cancel` for it, streamed or buffered (tools.md section 3.2). The phone speaks a confirmation request only for a `turn_id` it sent by voice. When the header is absent, each `tool.invoke` gets a fresh `turn_id`, as before.

**A retried turn is idempotent.** A turn that carries the header and is recorded (`store` not `false`, 7.5) is keyed by `(chat, turn id)`, remembered as long as the chat's message lives (no expiry, nothing lost on restart). The id is not part of the message JSON.

- **The user message is stored once.** A turn whose `(chat, turn id)` already has a user message stores nothing and does not count a user turn (7.8). The same id in another chat is a different turn.
- **A stored reply is replayed.** If an assistant message directly follows the keyed user message, the server answers with that text in the same shape a fresh turn uses (the same SSE chunks and `[DONE]`, or the same JSON body) and the finish reason the reply was stored with (`stop`, or `length` when the turn ran out of tool steps; `stop` for a reply stored without one), with no model call, no tool call, and no title call. Otherwise (the usual failed turn) it runs the model again and stores the new reply normally.
- **A tool that ran does not run again.** Each call a keyed turn dispatches is recorded under `(chat, turn id, call index)`, the index counting every call the model emits in the turn, across steps. The recorded outcome is the tool, its arguments, and a terminal status of `ok` or `denied` with its result. On a rerun, a call with the same tool and arguments as a recorded one is not dispatched: the model is given the recorded result. The record at the call's own index is tried first, then any other unused record, so a rerun that reorders or shifts its calls still finds each result, and each record serves one call per run. A call with no recorded outcome (the Mac or the stream died before it finished, or it ended `error`, `timeout` or `unavailable`) is dispatched again, since the Mac cannot know whether it took effect, and a high-risk one asks for confirmation again. A call that matches no unused record is dispatched as a new call and recorded at the next free index, so it never replaces an earlier record. A failure to record a call that already ran is logged and the turn goes on (its audit row is still written); that call simply runs again on a retry.
- **Two requests at once.** Requests with one `(chat, turn id)` run one at a time. The second waits (up to 30 s) for the first, then finds its stored reply and replays it. If the first does not finish in time the second is `503 busy_retry` and wrote nothing.
- **Not keyed.** A turn with no header and a `store: false` turn behave as before and are never deduplicated. A turn that creates its chat is stored under its id like any other, but the chat is new, so it can never match an earlier attempt.

### 7.8 Wake-word turns: `X-Sotto-Origin`

Most "Hey sotto" requests are one-off commands ("set a timer"), and listing each as a chat would bury the conversations the owner wants to return to. The optional `X-Sotto-Origin` request header says a turn came from the phone's wake-word overlay (`SottoVoiceInteractionSession`, which the assist gesture also lands in), so the chat it starts is kept out of the chat list. Like the headers in 7.7 it grants nothing.

| Header | Meaning |
| --- | --- |
| `X-Sotto-Origin` | `wake` when the wake-word overlay sent the turn. The phone sends it from the overlay only, never from in-app voice mode or a typed turn. |

- **Value.** `wake` is the only accepted value, matched exactly after trimming surrounding whitespace. Any other non-blank value (`app` included, and `Wake`) is a `400` `invalid_request_error` with `code` `invalid_origin` and `param` `X-Sotto-Origin`, returned before any side effect: no chat or project is created and no message is written.
- **Absent.** A missing, blank, or whitespace-only header means the turn came from the app. The chat it creates is an ordinary listed chat with `origin` `app`.
- **A chat it creates** (no `chat_id`, `store` not `false`) has `origin` `wake` and `hidden` `true`: the apps show it under the drawer's "Voice commands" row (`GET /v1/chats?hidden=true`, `data-and-rest.md` 4.5), not in the chat list. The visible chat list is `GET /v1/chats` (or `?hidden=false`, the same thing): a listing with no `hidden` filter leaves hidden chats out, so a client that predates voice chats never lists every voice command. `?hidden=any` lists both. A chat the turn names keeps its own origin, so a wake turn on a listed app chat leaves it listed.

**Every recorded turn counts.** When a turn stores its user message (anything but `store: false`, which records nothing, 7.5), the server counts it on the chat (`user_turns`) and moves the chat's `last_activity_at` to now, so the chat list (ordered by last activity) puts it first. The fused `POST /v1/voice/turn` does the same when it stores a non-empty transcript, as an app turn; an empty transcript, like a request with no user text, counts nothing.

**Promotion.** A hidden chat moves into the chat list, permanently (`hidden` becomes `false`), when:

1. a turn **without** `X-Sotto-Origin: wake` is recorded on it: the owner came back to it from the app, typing or in in-app voice mode;
2. its third user turn is recorded, wake turns included (`PROMOTE_AFTER_USER_TURNS` is 3): it became a real back-and-forth;
3. the owner chooses "Keep" (`PATCH /v1/chats/{id}` with `"hidden": false`, `data-and-rest.md` 4.8).

Reading a hidden chat (its listing or its messages) never promotes it. The count and the promotion are one store write (`ChatStore.record_turn`), so two turns recorded at once both count.

### 7.9 Phone-handled turns: `POST /v1/local-turns`

The phone answers a few simple commands itself (a timer, an alarm, the battery, the flashlight, a media key) without a round trip. It reports each exchange afterwards so the chat on the Mac, the drawer and the audit trail hold it (fast-path design, section 2). A completion carries no such record.

`POST /v1/local-turns` carries one record. It is peer-authenticated like a completion, and a locked Mac answers `503` `orchestrator_locked` (the phone keeps the record and retries).

```json
{
  "turn_id": "0b6e3f9c-2c5a-4d61-9a7e-3b1f5e2d8c40",
  "occurred_at": 1762450123.4,
  "user": "Set a timer for five minutes.",
  "assistant": "Timer set for five minutes.",
  "tool": {"name": "set_timer", "status": "ok", "arguments": {"duration_seconds": 300}, "error_code": null}
}
```

| Field | Rule |
| --- | --- |
| `turn_id` | 8 to 64 ASCII letters, digits or hyphens, as in 7.7. With the verified peer it is the idempotency key. |
| `occurred_at` | A finite JSON number (not a string or boolean), Unix seconds on the phone's clock. |
| `user`, `assistant` | Non-blank, at most 2000 characters each. |
| `tool` | `null`, or an object. `name` is one of `set_timer`, `set_alarm`, `get_battery`, `toggle_flashlight`, `media_control`. `status` is one of `ok`, `denied`, `error`, `unavailable`, `timeout`. `arguments` is an object valid against the tool's schema (tools.md 6). `error_code` is `null` or at most 64 characters. |

**Routing.** The chat is resolved by the rules of 7.1 to 7.4 and 7.8: the `X-Sotto-Chat-Id`, `X-Sotto-Project-Id` and `X-Sotto-Origin` headers, with no body ids. No chat header creates a chat (hidden when `X-Sotto-Origin: wake`), titled with the stand-in of 7.6 and never by a model. A named chat that has no title and no messages takes the stand-in too. The ids are echoed in the `X-Sotto-Chat-Id` and `X-Sotto-Project-Id` response headers and in the body, `{"turn_id", "chat_id", "project_id"}`, where the project is the chat's project now.

| Answer | Meaning |
| --- | --- |
| `201` | The record was stored. |
| `200` | The record was already held (a retry after a lost answer, or the loser of two sends of one record at once). Nothing was written, and the ids are those of the stored chat, whatever headers the retry carried. |
| `400` `invalid_origin` | As 7.8. Nothing was written. |
| `404` `chat_not_found` / `project_not_found` | As for a completion. |
| `422` `schema_validation` | The body failed the rules above. Nothing was written, and the record can never succeed. |
| `403` `peer_header_required` | The peer header the Mac requires is missing. Nothing was written. |
| `503` `orchestrator_locked` | The Mac is locked. |
| `503` `rotation_in_progress` | A key rotation is running. Nothing was written, and the phone keeps the record and retries. |

**Idempotency.** A record is unique on `(verified peer, turn_id)`, remembered while its chat lives (deleting the chat or its project forgets it). The same `turn_id` from another peer is a different record. The claim and both messages are one transaction.

**Time.** The user message is stored at `occurred_at` and the assistant message 1 ms later, with `occurred_at` first clamped to no later than receipt and no earlier than 7 days before it. The chat's `last_activity_at` becomes the later of its value and that time. Messages list in `created_at` order (data-and-rest.md 4.7), so a record flushed late sorts among Mac turns by when it happened. A record back-dated before a shared chat's note-extraction watermark is not seen by that extraction (memory.md section 11), so do not rely on extraction reading every record.

**Not a turn.** A record is not counted in `user_turns` and never promotes a hidden chat (7.8), so a wake session of "pause", "next", "next" leaves one hidden chat. A Mac turn in the same chat counts and promotes as usual. No model call is made.

**Audit.** A record with a `tool` writes one `tool_invocations` row when a trail is kept, with `source` `phone` (tools.md 7.1). If the Mac's own tool policy for that chat has the tool off, the record is still stored (the action happened) and a warning is logged.

## 8. Streaming versus non-streaming

The single field `stream` selects the response form. Everything else about the request is identical.

### 8.1 Non-streamed response (`stream` omitted or `false`)

`200 OK`, `Content-Type: application/json`. Body shape (extends `ChatCompletionResponse` in `schemas.py`):

| Field | Type | Notes |
| --- | --- | --- |
| `id` | string | `chatcmpl-<hex>`. Stable for this completion. |
| `object` | string | Always `"chat.completion"`. |
| `created` | integer | Unix seconds at creation. |
| `model` | string | The backend tag that served the turn (section 6). |
| `choices` | array | Exactly one element. See below. |
| `usage` | object | Always present. `{prompt_tokens, completion_tokens, total_tokens}`. |
| `project_id` | string | sotto extension. Resolved project id. |
| `chat_id` | string or null | sotto extension. Resolved chat id, or null for a `store: false` turn that resolved no chat (7.5). |
| `sotto_activity` | array | sotto extension. The turn's activity items (same object as the streamed `sotto.activity` `item`), settled, in first-seen order, the `served` item last. Omitted (not null) when the turn had no activity, as on a retried turn whose stored reply predates the list. A retried turn (7.7) returns the stored items. Stock clients ignore it; `choices[0].message.content` is unchanged. |

Each choice:

```json
{
  "index": 0,
  "message": { "role": "assistant", "content": "..." },
  "finish_reason": "stop"
}
```

`finish_reason` values: `stop` (natural end or stop sequence hit), `length` (hit `max_tokens` or context limit), `tool_calls` (model requested a tool; tool payload shape is out of scope here and will be specified with the tool contract). `content_filter` is not used by sotto.

### 8.2 Streamed response (`stream: true`): exact SSE shape

`200 OK` with these response headers:

```
Content-Type: text/event-stream; charset=utf-8
Cache-Control: no-cache
Connection: keep-alive
X-Accel-Buffering: no
X-Sotto-Project-Id: <resolved>
X-Sotto-Chat-Id: <resolved>
```

`X-Sotto-Chat-Id` is omitted (not sent empty) on a `store: false` turn that resolved no chat, per 7.5.

The body is a Server-Sent Events stream. Each SSE event is a single `data:` line whose value is a compact JSON object of type `chat.completion.chunk`, terminated by a blank line (`\n\n`). No `event:` or `id:` SSE fields are used. The stream ends with a literal sentinel event `data: [DONE]` followed by a blank line. `[DONE]` is the raw six-character string, not JSON.

The chunk object:

| Field | Type | Notes |
| --- | --- | --- |
| `id` | string | Same `chatcmpl-<hex>` for every chunk in this response. |
| `object` | string | Always `"chat.completion.chunk"`. |
| `created` | integer | Same value for every chunk in this response. |
| `model` | string | The backend tag that served the turn. Same for every chunk. |
| `choices` | array | One element while generating; empty array on the optional usage-only final chunk. |
| `usage` | object or null | `null` (or absent) on all chunks except the optional usage-only chunk (8.5). |

Each `choices[0]` element is a delta:

```json
{ "index": 0, "delta": { ... }, "finish_reason": null }
```

Between the role-first and terminal chunks the stream may also carry activity events, each its own `data:` line, not chunk-shaped:

```json
{ "object": "sotto.activity", "item": { "id": "tool_0_0", "kind": "tool", "state": "running", "label": "Searching the web", "tool": "web_search", "started_at": 1782950401.2, "ended_at": null, "summary": null, "detail": null } }
```

`item` always has exactly these nine keys. `kind` is `tool`, `context`, `thinking` or `served`; `state` is `running`, `done`, `failed` or `skipped`. `label` is at most 80 characters, `summary` at most 80, `detail` at most 4000, all plain text, cut with a trailing `...`. An item that starts `running` is sent twice with the same `id`; one settled when first known is sent once. A client replaces by `id` and keeps first-seen order.

### 8.3 Required chunk sequence

A conforming stream MUST emit these steps in this order, with one addition: zero or more `sotto.activity` events (8.4) may appear between the role-first chunk and the terminal chunk, interleaved with the content chunks.

1. Role-first chunk. The very first chunk's delta announces the role and carries no content: `"delta": {"role": "assistant"}` (it MAY also carry `"content": ""`). `finish_reason` is `null`.
2. Content chunks. Zero or more chunks, each `"delta": {"content": "<fragment>"}`, `finish_reason` `null`. Concatenating every `content` fragment in order yields the full assistant message. Fragment boundaries are not semantically meaningful; clients MUST NOT assume one fragment equals one token or one word. The server SHOULD flush on sentence boundaries so the phone can begin TTS on the first sentence.
3. Terminal chunk. Exactly one chunk with an empty delta `"delta": {}` and a non-null `finish_reason` (`stop`, `length`, or `tool_calls`). This chunk carries no content.
4. Optional usage-only chunk. Present only if requested (8.5). `"choices": []` and a populated `usage` object.
5. Sentinel. `data: [DONE]\n\n`.

Between step 4 and step 5 the server MAY emit sotto's out-of-band memory-capture artifact (`memory.md` section 7; a stock client ignores it per 8.4), and it finishes the post-reply work of 7.6 (the new chat's title), which emits nothing. A client MAY therefore read `[DONE]` as "the chat record, title included, is settled".

The server SHOULD send chunks as they are produced and MUST NOT buffer the whole completion before emitting the first chunk; first-token latency is a product requirement (voice turns start speaking on the first sentence).

### 8.4 Heartbeats

To keep the iroh stream and any intermediary from idling out during model think time, the server MAY emit SSE comment lines (a line beginning with `:`) as heartbeats, for example `: ping\n\n`. Clients MUST ignore any line that is an SSE comment and any `data:` payload that is not valid chunk JSON and is not `[DONE]`.

A `sotto.activity` event is one a stock client ignores: it is valid JSON whose `object` is not `chat.completion.chunk` and which has no `choices`. Clients MUST NOT count it as a chunk.

### 8.5 Usage accounting in streams

Matching OpenAI semantics exactly:

- If the request omits `stream_options` or sets `stream_options.include_usage` to `false`, the stream MUST NOT include a usage-only chunk, and `usage` on every content chunk is `null` or absent.
- If `stream_options.include_usage` is `true`, the server MUST, after the terminal chunk and before `[DONE]`, emit exactly one additional chunk with `"choices": []` and a fully populated `usage` object. All earlier chunks still carry `usage: null`.

Clients that want token counts from a stream MUST set `{"stream_options": {"include_usage": true}}`. The sotto phone client SHOULD set it.

### 8.6 finish_reason placement

`finish_reason` is `null` on the role-first chunk and on every content chunk. It is non-null only on the terminal chunk. The usage-only chunk has no choices and therefore no `finish_reason`. There is never more than one non-null `finish_reason` per response.

## 9. Error envelope

All errors (streamed or not) use the OpenAI error envelope. This replaces FastAPI's default `{"detail": ...}`.

```json
{
  "error": {
    "message": "human readable explanation",
    "type": "invalid_request_error",
    "param": "messages",
    "code": "messages_empty"
  }
}
```

- `message` (string, required): human-readable.
- `type` (string, required): one of `invalid_request_error`, `not_found`, `rate_limit_error`, `server_error`, `upstream_error`, `service_unavailable`.
- `param` (string or null): the offending field when applicable.
- `code` (string or null): a stable machine code.

### 9.1 Status, type, and code matrix

| HTTP | `type` | Example `code` | Cause |
| --- | --- | --- | --- |
| 400 | `invalid_request_error` | `messages_empty` | `messages` missing or empty. |
| 400 | `invalid_request_error` | `id_conflict` | Header and body id disagree (7.3). |
| 400 | `invalid_request_error` | `invalid_stream_options` | Malformed `stream_options`. |
| 400 | `invalid_request_error` | `invalid_think` | A non-blank `X-Sotto-Think` is not `1`, `true`, or `yes` (7.7). A blank one is treated as absent. |
| 400 | `invalid_request_error` | `invalid_turn_id` | A non-blank `X-Sotto-Turn-Id` is not 8 to 64 letters, digits, or hyphens (7.7). A blank one is treated as absent. |
| 400 | `invalid_request_error` | `invalid_origin` | A non-blank `X-Sotto-Origin` other than `wake` (7.8), or a chat origin other than `app` or `wake` reached the store. A blank header is treated as absent. |
| 400 | `invalid_request_error` | `invalid_key` | `POST /v1/rotate-key` (or unlock): a key is not base64 of exactly 32 bytes, or `new_key` equals `old_key`. `param` names the field (`old_key`, `new_key`, or `key`). |
| 400 | `invalid_request_error` | `model_not_chat_capable` | A model switch named an installed model that cannot chat, such as an embedding model (section 6.1). |
| 404 | `not_found` | `model_not_found` | A completion's `model` is not `"sotto"`, or a model-management tag is unknown to the backend (section 6). |
| 404 | `not_found` | `project_not_found` | Unknown `project_id`. |
| 404 | `not_found` | `chat_not_found` | Unknown `chat_id` under the project. |
| 409 | `invalid_request_error` | `chat_not_in_project` | `PATCH /v1/chats/{id}` asked to share a chat that is not in a project other than the default one (`data-and-rest.md` 4.8). |
| 409 | `invalid_request_error` | `notes_write_refused` | A project-notes write lost to the owner making the chat private or moving it meanwhile; nothing was written. |
| 400 | `invalid_request_error` | `key_required` | `POST /v1/unlock` carried no key and the orchestrator holds none that opens the store (none held, or the held key failed the canary and was dropped). It stays locked. Deliver the key from the paired phone (`config-and-secrets.md` 8.2). |
| 409 | `invalid_request_error` | `key_mismatch` | `POST /v1/unlock` offered a key that does not open the store's sealed canary and does not open every sampled sealed row (a bit-rotted canary on a consistent store repairs; a store mixing two keys is decided by its canary), or, on a store with no canary yet or one that is not an envelope, no sealed row. If the current key is refused on a store with a corrupted canary, delete the `store_canary` row and unlock with the current key first; otherwise retry only with a different key (`config-and-secrets.md` 8.2). The orchestrator stays locked, holds no key, and bumps no epoch. `param` is `key`; the message carries no key or ciphertext material. |
| 409 | `invalid_request_error` | `key_mismatch` | `POST /v1/rotate-key` sent an `old_key` that is not the key the orchestrator holds (`param` `old_key`), or `POST /v1/rotate-key/confirm` sent a key that is not the held key or does not open the live canary (`param` `key`). Nothing changed. Do not retry the same key. |
| 409 | `invalid_request_error` | `encryption_disabled` | `POST /v1/rotate-key` on a store with encryption off. Nothing to rotate. |
| 409 | `invalid_request_error` | `rotation_in_progress` | `POST /v1/rotate-key` while another rotation is running, or `POST /v1/unlock` or `POST /v1/rotate-key/confirm` while one runs or just switched the key. Carries `Retry-After: 2` on unlock and confirm. Wait, then retry. |
| 409 | `invalid_request_error` | `stale_tool_policy` | A stamped `PUT /v1/tools/policy` lost to a newer delete of that toggle, so there is no row to return (tools.md 4.4). |
| 422 | `invalid_request_error` | `schema_validation` | Body fails schema validation. |
| 429 | `rate_limit_error` | `backend_busy` | Backend at capacity. |
| 500 | `server_error` | `internal_error` | Unexpected server fault. |
| 500 | `server_error` | `model_prefs_unwritable` | A model switch could not be saved; the model in use is unchanged (section 6.1). |
| 500 | `server_error` | `rotation_failed` | `POST /v1/rotate-key` could not re-encrypt or verify the store. The transaction was rolled back: the store is untouched and the old key still works. The message names the failing column (a value sealed under a third key, for example). |
| 500 | `server_error` | `copy_not_deleted` | `POST /v1/rotate-key/confirm` proved the key but could not delete the pre-rotation copy. Remove `<store>.pre-rotation` by hand. |
| 502 | `upstream_error` | `model_backend_unavailable` | LLM backend (Ollama or MLX) unreachable or errored. |
| 503 | `service_unavailable` | `orchestrator_locked` | The orchestrator is locked: a panic lock, or encryption on with no key held (every path except the exempt ones is refused). A key switch that failed after a rotation committed also ends here until the phone delivers the new key. |
| 503 | `service_unavailable` | `rotation_in_progress` | A store key rotation is running (9.3), or a write met its short window where sealing is refused. Every path except the health probes, `/v1/lock`, `/v1/unlock`, `/v1/rotate-key` and `/v1/rotate-key/confirm` is refused (the last two answer for themselves). Carries `Retry-After: 2`. Retry the same request. |
| 503 | `service_unavailable` | `busy_retry` | The store gave up locking a chat that kept moving to other projects (`Retry-After: 1`), a retried turn waited 30 s for the attempt still running under its `X-Sotto-Turn-Id` (7.7; `Retry-After: 1`), or `POST /v1/rotate-key` could not quiesce in time (`Retry-After: 2`, 9.3). Nothing was written. Retry. |
| 503 | `service_unavailable` | `sync_starting` | A tool switch (`PUT /v1/tools/policy`, a project's `tool_overrides`, a project delete) arrived with phone sync configured before the sidecar reported the Mac's endpoint id (waited 5 s); nothing was written. Retry. |

> Note: FastAPI request-body validation defaults to `422` with its own shape. To honor this contract, the orchestrator MUST install an exception handler that re-wraps `RequestValidationError` and `HTTPException` into the envelope above. The chosen status for body-schema failures is `422` with `type` `invalid_request_error` and `code` `schema_validation`; the explicit empty-messages guard returns `400` `messages_empty`.

### 9.2 Errors during a stream

Once `200` and the SSE headers are sent, the HTTP status can no longer change. If generation fails mid-stream, the server MUST emit one final SSE event whose `data:` payload is the error envelope wrapped under an `error` key, then close the stream WITHOUT sending `[DONE]`:

```
data: {"error": {"message": "model backend disconnected", "type": "upstream_error", "param": null, "code": "model_backend_unavailable"}}

```

Clients MUST treat a stream that ends without `[DONE]` as failed, and MUST treat any `data:` event containing a top-level `error` key as terminal. Absence of `[DONE]` is the definitive incomplete signal.

### 9.3 Store key rotation: `POST /v1/rotate-key`

Re-encrypts the whole store under a new key (`config-and-secrets.md` 8.2). Peer-authenticated like every data-plane route: unlike `/v1/unlock` it is not exempt from the peer-header backstop or from the lock gate, so a locked store answers `503 orchestrator_locked` before the body is read.

```http
POST /v1/rotate-key HTTP/1.1
Content-Type: application/json

{"old_key": "<base64 of 32 bytes>", "new_key": "<base64 of 32 bytes>"}
```

| Answer | Meaning |
| --- | --- |
| `200 {"status": "rotated"}` | Committed and verified. The Mac now holds `new_key`, the sync epoch was bumped, and only `new_key` unlocks the store. Promote the new key. |
| `400 invalid_key` | A key is malformed, or `new_key` equals `old_key`. Nothing changed. |
| `409 encryption_disabled` | Encryption is off. Nothing changed. |
| `409 key_mismatch` (`param` `old_key`) | `old_key` is not the held key. Nothing changed. |
| `409 rotation_in_progress` | Another rotation is running. Nothing changed by this call. |
| `503 orchestrator_locked` | Locked before the call, or a panic lock landed mid-rewrite (rolled back, nothing changed). |
| `503 busy_retry` (`Retry-After: 2`) | Requests in flight did not finish within 30 s, or detached sync writes or background store calls did not finish within 10 s after that. Nothing changed. Retry. |
| `500 rotation_failed` | The rewrite or its verification failed and was rolled back. Nothing changed; the old key still works. Discard the pending key. |

While a rotation runs, every other non-control path answers `503 rotation_in_progress` with `Retry-After: 2` (9.1), except that a request with no peer header still gets its normal `403 peer_header_required`. `POST /v1/unlock` answers `409 rotation_in_progress` (`Retry-After: 2`) before it proves or holds any key; `POST /v1/lock` stays reachable and wins. After the quiesce, a write that still tries to seal under the old key is refused and surfaces as the same retryable 503, so no value is ever sealed under a key the store is leaving. That is not a panic lock: no key is dropped. The call itself takes seconds, so a client should allow a long read timeout.

Nothing after the commit can change the answer: if the key switch, the epoch bump, the sealing resume, the flag release or the sync resume fails, the failure is logged and the response is still `200 {"status": "rotated"}`. A failed key switch also locks the Mac itself (no key held, `503 orchestrator_locked`, sync paused) so nothing seals under the old key into the new store; the phone's deliverer then sends the new key, which opens the canary. A `500` is therefore only ever `rotation_failed` (rolled back), and a client may treat any other `5xx` as unknown, not as nothing changed.

A response lost after the commit (a dropped link) is the one ambiguous case. The Mac then holds `new_key` and answers `409 key_mismatch` to the old one on the next unlock; the client retries once with the pending key before reporting a mismatch.

### 9.3.1 Confirming a rotation: `POST /v1/rotate-key/confirm`

The Mac stays unlocked after a rotation, so no unlock follows it. The phone calls this once it has promoted and backed up the new key. It proves the key and deletes the pre-rotation copy (`config-and-secrets.md` 8.2), and changes nothing else: no epoch bump, no acceptor resume. Peer-authenticated and refused while locked, like 9.3.

```http
POST /v1/rotate-key/confirm HTTP/1.1
Content-Type: application/json

{"key": "<base64 of 32 bytes>", "probe": false}
```

`probe` is optional, a strict boolean, and defaults to `false`; an unknown field or a non-boolean `probe` is a `422` (never a delete). With `"probe": true` the route runs every check below but never deletes the copy and answers `200 {"status": "verified"}`. The phone uses it to learn whether the Mac holds a pending key before that key is backed up, so the copy survives until the backup is done (a real confirm) or the first unlock with the new key.

| Answer | Meaning |
| --- | --- |
| `200 {"status": "verified"}` | Probe only: the key is the held key and opens the live canary. The copy is untouched. |
| `200 {"status": "confirmed"}` | The key is the held key and opens the live canary, and no pre-rotation copy remains (also when there was none). |
| `400 invalid_key` | The key is malformed. |
| `409 key_mismatch` (`param` `key`) | Not the held key, or it does not open the live canary. The copy is untouched. |
| `409 rotation_in_progress` (`Retry-After: 2`) | A rotation is running. The copy is untouched. Retry. |
| `500 copy_not_deleted` | The copy could not be removed. Remove it by hand. |
| `503 orchestrator_locked` | Locked. The first unlock with the new key deletes the copy instead. |

Retrying is safe: a confirm with no copy pending is `200`.

No key material is ever in a response or a log line.

## 10. Versioning and compatibility rules

- Additive only within a version: new optional request fields and new optional response fields may appear at any time. Clients MUST ignore unknown response fields. The server MUST ignore unknown request fields.
- The five-step stream sequence (section 8.3), the `[DONE]` sentinel, the `chat.completion` / `chat.completion.chunk` object discriminators, and the error envelope (section 9) are stable guarantees. A breaking change to any of them requires a new base path (`/v2`).
- The request `model` value `"sotto"` (section 6) is stable. Which backend tag serves it is a deployment choice, reported in the response `model`, and changing it is not a contract change.

## 11. Worked transcripts

### 11.1 Non-streamed request

```http
POST /v1/chat/completions HTTP/1.1
Host: 127.0.0.1:8000
Content-Type: application/json
Authorization: Bearer sotto-local
X-Sotto-Project-Id: proj_home
X-Sotto-Chat-Id: chat_456

{
  "model": "sotto",
  "messages": [
    {"role": "system", "content": "You are sotto. Reply in plain speech."},
    {"role": "user", "content": "What time is sunset today?"}
  ]
}
```

### 11.2 Non-streamed response

```http
HTTP/1.1 200 OK
Content-Type: application/json
X-Sotto-Project-Id: proj_home
X-Sotto-Chat-Id: chat_456

{
  "id": "chatcmpl-9f1c0b2a7d6e4f0a",
  "object": "chat.completion",
  "created": 1751049600,
  "model": "gemma4:26b-mlx",
  "project_id": "proj_home",
  "chat_id": "chat_456",
  "choices": [
    {
      "index": 0,
      "message": {"role": "assistant", "content": "Sunset is at 8:24 PM today."},
      "finish_reason": "stop"
    }
  ],
  "usage": {"prompt_tokens": 24, "completion_tokens": 9, "total_tokens": 33}
}
```

### 11.3 Streamed request (with usage)

```http
POST /v1/chat/completions HTTP/1.1
Host: 127.0.0.1:8000
Content-Type: application/json
Authorization: Bearer sotto-local
X-Sotto-Project-Id: proj_home

{
  "model": "sotto",
  "messages": [{"role": "user", "content": "Say hello in three words."}],
  "stream": true,
  "stream_options": {"include_usage": true}
}
```

Note: no `X-Sotto-Chat-Id` was sent, so the server creates a new chat and returns its id in the response headers.

### 11.4 Streamed response transcript

Response headers:

```http
HTTP/1.1 200 OK
Content-Type: text/event-stream; charset=utf-8
Cache-Control: no-cache
X-Accel-Buffering: no
X-Sotto-Project-Id: proj_home
X-Sotto-Chat-Id: chat_789
```

Event stream (blank line after each event omitted here only for readability; on the wire every event ends with `\n\n`):

```
data: {"id":"chatcmpl-aa01","object":"chat.completion.chunk","created":1751049601,"model":"gemma4:26b-mlx","choices":[{"index":0,"delta":{"role":"assistant"},"finish_reason":null}],"usage":null}

data: {"id":"chatcmpl-aa01","object":"chat.completion.chunk","created":1751049601,"model":"gemma4:26b-mlx","choices":[{"index":0,"delta":{"content":"Hello"},"finish_reason":null}],"usage":null}

data: {"id":"chatcmpl-aa01","object":"chat.completion.chunk","created":1751049601,"model":"gemma4:26b-mlx","choices":[{"index":0,"delta":{"content":" there"},"finish_reason":null}],"usage":null}

data: {"id":"chatcmpl-aa01","object":"chat.completion.chunk","created":1751049601,"model":"gemma4:26b-mlx","choices":[{"index":0,"delta":{"content":" friend"},"finish_reason":null}],"usage":null}

data: {"id":"chatcmpl-aa01","object":"chat.completion.chunk","created":1751049601,"model":"gemma4:26b-mlx","choices":[{"index":0,"delta":{},"finish_reason":"stop"}],"usage":null}

data: {"id":"chatcmpl-aa01","object":"chat.completion.chunk","created":1751049601,"model":"gemma4:26b-mlx","choices":[],"usage":{"prompt_tokens":12,"completion_tokens":3,"total_tokens":15}}

data: [DONE]

```

Concatenating the content deltas yields `Hello there friend`.

### 11.5 Error: empty messages

```http
HTTP/1.1 400 Bad Request
Content-Type: application/json

{
  "error": {
    "message": "messages must not be empty",
    "type": "invalid_request_error",
    "param": "messages",
    "code": "messages_empty"
  }
}
```

### 11.6 Error mid-stream

```
data: {"id":"chatcmpl-bb02","object":"chat.completion.chunk","created":1751049602,"model":"gemma4:26b-mlx","choices":[{"index":0,"delta":{"role":"assistant"},"finish_reason":null}],"usage":null}

data: {"id":"chatcmpl-bb02","object":"chat.completion.chunk","created":1751049602,"model":"gemma4:26b-mlx","choices":[{"index":0,"delta":{"content":"Let me check"},"finish_reason":null}],"usage":null}

data: {"error":{"message":"model backend disconnected","type":"upstream_error","param":null,"code":"model_backend_unavailable"}}

```

The stream ends here with no `[DONE]`, so the client treats the turn as failed.

## 12. Conformance checklist

A server implementation conforms when:

- [ ] `GET /health` returns `{"status":"ok","version":"<semver>"}`.
- [ ] Non-streamed responses match section 8.1, including `project_id`, `chat_id`, and `usage`, with `object` `chat.completion`.
- [ ] Streamed responses follow the five-step sequence in 8.3 (plus interleaved activity events) with `object` `chat.completion.chunk`, terminating in `data: [DONE]`.
- [ ] Activity events (`object` `sotto.activity`) never break a stock client: they sit between the role-first and terminal chunks, are not chunk-shaped, and an OpenAI SDK reads the reply and the single `finish_reason` unchanged.
- [ ] The role-first chunk carries `delta.role` and no content; content chunks carry only `delta.content`; the terminal chunk carries `delta: {}` and the only non-null `finish_reason`.
- [ ] `stream_options.include_usage` is honored exactly per 8.5 (usage-only chunk present iff true).
- [ ] A completion with `model` `"sotto"` runs on the selected model and reports its backend tag in the body and every chunk; any other `model` returns `404 model_not_found` (section 6).
- [ ] `X-Sotto-Project-Id` / `X-Sotto-Chat-Id` headers are canonical, body fields are accepted as fallback, conflicts return `id_conflict`, and resolved ids are echoed in response headers (and body for non-streamed).
- [ ] A missing `chat_id` creates a chat via `ChatStore` and returns its id.
- [ ] `store: false` creates no chat and persists no message, still 404s an unknown `chat_id`, and omits the `X-Sotto-Chat-Id` header (body `chat_id` null) when no chat was supplied.
- [ ] All errors use the envelope in section 9, including the mid-stream error event with no trailing `[DONE]`.
- [ ] Unknown OpenAI request fields are ignored, not rejected.
- [ ] No `Authorization` value is required or validated.

A client implementation conforms when:

- [ ] It points the OpenAI SDK (or equivalent) at the local sidecar base URL with a placeholder API key.
- [ ] It sends project and chat routing via the canonical headers.
- [ ] It reconstructs the assistant message by concatenating `delta.content` in order, ignoring fragment boundaries.
- [ ] It treats a stream lacking `[DONE]`, or any event with a top-level `error` key, as a failed turn.
- [ ] It ignores SSE comment lines, unknown response fields, and unknown response headers.
- [ ] It persists the echoed `chat_id` when it did not supply one.

