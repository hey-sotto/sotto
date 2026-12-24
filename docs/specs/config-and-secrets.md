# sotto contract: configuration and secrets

> Status: living contract. This document is the single source of truth for sotto configuration and secret handling. It changes as the system grows. When it disagrees with `docs/index.html`, the design page is the intent and this spec is corrected to match. When code disagrees with this spec, treat it as a bug in the code or a PR against this spec, never a silent divergence.

## 1. Why this document exists

sotto is built from independent pieces that must agree on a small set of names and shapes without ever reading each other's source:

- the Python orchestrator (`server/orchestrator/`),
- the Rust iroh sidecar daemon (one implementation, shared by all hosts),
- the Kotlin app (`app/`),
- the Swift mac-app supervisor (`mac-app/`),
- the two Docker Compose stacks (`server/docker-compose.yml`, `deploy/compose.linux-nvidia.yml`).

Two agents implementing opposite sides of any of these boundaries should be able to read only this file and produce code that connects on the first try. To that end, every configuration variable, every secret, every file path, and every default is named and pinned here.

Scope: this spec covers configuration (the knobs) and secrets (the sensitive material). The wire protocol of the OpenAI-compatible HTTP surface (request and response bodies, SSE streaming) lives in the API contract spec; this document only fixes the variables that decide where that surface binds and which models it drives.

## 2. Configuration model and precedence

sotto server-side processes are configured by environment variables. A process resolves each value in this order, first hit wins:

1. a real environment variable already set in the process (what Compose injects, what a launchd or systemd unit sets),
2. a variable loaded from a `.env` file in the working directory, if present,
3. the documented default in this spec.

Rules that both sides of every boundary must honor:

- The committed file is `.env.example`. It is the canonical template, it is tracked in git, and it contains no secrets, only placeholders and safe defaults.
- The real file is `.env`. It is never committed. `.gitignore` already excludes `.env`, `.env.local`, and `.env.*.local`. Do not force-add them.
- Every variable name uses the `SOTTO_` prefix except the two ecosystem-standard names the Compose files already use unprefixed: `OLLAMA_HOST` and `DATABASE_URL`. Do not rename those two; renaming breaks alignment with the existing compose files.
- Defaults are chosen so that a native macOS run with no `.env` at all still boots in a safe local-only posture (loopback binds, SQLite store, sidecar over a local socket).

The Kotlin app does not read `.env`. Its equivalent settings live in on-device preference storage, set during first-run setup and on the settings screen. Section 9 maps each relevant server variable to its app-side counterpart so the two sides stay coherent.

## 3. The canonical `.env.example`

This is the exact content of the committed `server/.env.example`. Copy it to `.env` and edit. Comments explain intent inline. Tags marked UNVERIFIED are human-acquisition tasks (see Section 6).

```bash
# ---------------------------------------------------------------------------
# sotto server configuration. Copy to .env and edit. NEVER commit .env.
# Every value here is a non-secret placeholder or a safe local default.
# Secrets (the iroh identity key) live in files referenced by path, not here.
# ---------------------------------------------------------------------------

# --- Model engine (Ollama) -------------------------------------------------
# Where the orchestrator reaches the LLM engine. OpenAI-compatible. A path
# prefix is preserved, so this may point at a gateway (see the optional proxy
# key below) as well as at Ollama directly.
#   macOS native / server compose: host-native Ollama over Metal.
#   Linux + NVIDIA compose:        the in-container ollama service.
OLLAMA_HOST=http://host.docker.internal:11434
# Optional, off by default: a bearer token sent on every backend request when
# OLLAMA_HOST points at an authenticating gateway (for example the self-hosted
# ollama-admin observable proxy). Leave unset for a direct, token-free Ollama.
# SOTTO_OLLAMA_API_KEY=

# --- Datastore (ChatStore backend) -----------------------------------------
# SQLite is the default native store. Postgres is the container variant.
# SQLite (default, native):
DATABASE_URL=sqlite+aiosqlite:///./data/sotto.db
# Postgres (container variant), example:
# DATABASE_URL=postgresql+asyncpg://sotto:sotto@db:5432/sotto
# Fail-closed startup (Section 8.1). Off by default so a first run creates the
# store. Set truthy when the store lives on a separate volume that must be
# mounted: an absent store location then aborts startup instead of creating an
# empty store on the boot disk.
# SOTTO_STORE_REQUIRE_EXISTING=1

# --- Model ---------------------------------------------------------------
# sotto runs one model. Pick it in either app (the choice is saved in
# SOTTO_MODEL_PREFS_FILE). Unset, the server uses SOTTO_MODEL, else the
# recommended model from the packaged evaluation data (eval/comparison).
# On Linux + NVIDIA set a GGUF tag, for example gemma4:26b.
# SOTTO_MODEL=
SOTTO_EMBED_MODEL=nomic-embed-text     # embeddings for RAG over files/memories

# --- Speech services -------------------------------------------------------
SOTTO_STT_URL=http://127.0.0.1:8001   # recognizer base URL read by the orchestrator today
SOTTO_STT_MODEL=parakeet-tdt-0.6b-v2  # Parakeet TDT 0.6B v2 (English) on the Mac
SOTTO_TTS_HOST=http://127.0.0.1:8880  # Kokoro-FastAPI /v1/audio/speech
SOTTO_TTS_VOICE=af_heart              # default Kokoro voice

# --- Orchestrator bind -----------------------------------------------------
# Native default is loopback (no public surface; the sidecar is the only
# remote path in). Containers override to 0.0.0.0 so the published port works.
SOTTO_ORCH_HOST=127.0.0.1
SOTTO_ORCH_PORT=8000

# --- iroh sidecar ----------------------------------------------------------
# The sidecar reads these env vars; an explicit CLI flag overrides the env var.
# Local IPC socket the orchestrator, mac-app, and (its own copy) the app use
# to talk to the Rust sidecar. One Rust impl, one socket protocol.
SOTTO_SIDECAR_SOCKET=./run/iroh.sock
# Directory holding sidecar state. The key and trust files below default to
# node.key and trust.json within it unless their explicit paths are set.
SOTTO_SIDECAR_STATE_DIR=./run/sidecar
# host:port the listener bridges accepted peer tunnels to (the orchestrator).
# Must track SOTTO_ORCH_HOST/SOTTO_ORCH_PORT.
SOTTO_SIDECAR_BACKEND=127.0.0.1:8000
# The sidecar's iroh identity secret key file. SECRET. 0600. Never committed.
# Defaults to <SOTTO_SIDECAR_STATE_DIR>/node.key; set to relocate it.
SOTTO_IROH_SECRET_KEY_FILE=./secrets/iroh_secret.key
# Peer public-key allowlist (the trust store), a JSON file the sidecar manages.
# Defaults to <SOTTO_SIDECAR_STATE_DIR>/trust.json; set to relocate it.
SOTTO_TRUST_STORE=./config/trust.json
# ALPN string that both peers must match to connect. Bump on protocol breaks.
SOTTO_IROH_ALPN=sotto/data/1
# UDP port the sidecar binds for QUIC. 0 = ephemeral (recommended).
SOTTO_IROH_BIND_PORT=0
# Relay fallback used only when a direct path cannot be punched. Empty = use
# the default n0 community relays. Set to your self-hosted relay to own it.
SOTTO_IROH_RELAY_URL=
# Directly-reachable posture (opt-in): extra publicly reachable addresses the
# Mac advertises so a dialer can reach it directly with no relay (host:port,
# comma-separated). Empty keeps the default outbound-only, no-public-endpoint
# posture. See transport.md section 6.4 before enabling, and harden the port.
SOTTO_IROH_PUBLIC_ADDRS=

# --- Logging ---------------------------------------------------------------
# One of: trace, debug, info, warn, error. Applies to orchestrator + sidecar.
SOTTO_LOG_LEVEL=info
```

## 4. Variable reference

Every variable, its owner, its consumers, and its contract. "Owner" is the process that defines the default; "Consumers" are the processes that read it.

### 4.1 Model engine

| Variable | Owner | Consumers | Contract |
| --- | --- | --- | --- |
| `OLLAMA_HOST` | orchestrator | orchestrator | Base URL of the OpenAI-compatible model engine. No trailing slash. The orchestrator appends OpenAI paths (for example `/v1/chat/completions`), preserving any path prefix, so a gateway base such as `http://host:3000/api/proxy` (an ollama-admin observable proxy) works. Native and `server/docker-compose.yml` use `http://host.docker.internal:11434`; `deploy/compose.linux-nvidia.yml` uses `http://ollama:11434`. Unprefixed by design; do not rename. |
| `SOTTO_OLLAMA_API_KEY` | orchestrator | orchestrator | Optional bearer token sent as `Authorization: Bearer` on every backend request. Empty for a direct, unauthenticated Ollama (the default). Set when `OLLAMA_HOST` points at an authenticated gateway (for example the ollama-admin observable proxy, which logs tokens, latency, and model per request). Secret: lives in `.env`, never in `.env.example`. |

### 4.2 Datastore

| Variable | Owner | Consumers | Contract |
| --- | --- | --- | --- |
| `DATABASE_URL` | orchestrator | orchestrator, Alembic | SQLAlchemy-style URL selecting the `ChatStore` backend. SQLite default uses the async driver form `sqlite+aiosqlite:///<path>`; Postgres uses `postgresql+asyncpg://user:pass@host:port/db`. The scheme alone decides which `ChatStore` implementation and which migration path is active. See Section 8. Unprefixed by design; do not rename. |
| `SOTTO_STORE_REQUIRE_EXISTING` | orchestrator | orchestrator | Fail-closed startup switch. Off by default so a zero-config first run creates the store. When truthy (`1`/`true`/`yes`/`on`), the orchestrator refuses to start if the configured SQLite store's location (its parent directory) is absent, rather than silently creating a fresh empty store on the boot disk. Set it when the store lives on a separate volume that must be mounted (for example a dedicated encrypted APFS volume). See Section 8.1. |
| `SOTTO_STORE_ENCRYPTION` | orchestrator | orchestrator | At-rest store encryption switch. Off by default (a plaintext store, zero-config). When truthy (`1`/`true`/`yes`/`on`), the sensitive store columns (message content, chat titles, tool-call arguments, project instructions, permission grants, memory content, and the sync change-log payload `sync_records.fields`) are sealed with AES-256-GCM before they touch disk. Encryption on with no key held is a valid, fail-closed **locked** state: the orchestrator serves nothing until the session key arrives. It is a startup error to run with encryption on and memory recall enabled (`SOTTO_MEMORY_ENABLED`), because the vector index is plaintext-derived. See Section 8.2. |
| `SOTTO_STORE_KEY` | orchestrator | orchestrator | Optional base64 of the 32 raw bytes of the AES-256 session key, the **local/dev bring-up path** so a developer can unlock the encrypted store without the phone in the loop. SECRET (Section 5): `.env` only, never committed, never logged. The canonical key source is the paired phone supplying it per session over the transport (`POST /v1/unlock`); leave this empty in any real deployment so the key never rests on the Mac's disk. See Section 8.2. |

### 4.3 Model

| Variable | Owner | Consumers | Contract |
| --- | --- | --- | --- |
| `SOTTO_MODEL` | orchestrator | orchestrator | Optional. The backend tag every turn runs on when no model has been picked in an app. Unset, the server uses the recommended model named in the packaged evaluation data (`eval/comparison/v1/comparison.json`). A pick saved in `SOTTO_MODEL_PREFS_FILE` wins over it. Set a GGUF tag (for example `gemma4:26b`) on Linux + NVIDIA, where the `*-mlx` tags do not run. |
| `SOTTO_MODEL_PREFS_FILE` | orchestrator | orchestrator | Path to the JSON file persisting the model picked in an app (#226, #418), so the choice survives a restart. Defaults to `model_prefs.json` in the orchestrator's data directory (`~/Library/Application Support/SOTTO/` on macOS, `$XDG_DATA_HOME/sotto/` elsewhere), beside the default SQLite database. The default never depends on the working directory, since launchd starts a service in `/`; a value you set should be an absolute path for the same reason. Not a secret; a missing file means nothing has been picked. Evaluation reports run on this Mac are saved in an `evaluations/` directory beside it, one file per model, and their verdicts win over the packaged ones in `GET /v1/models`. |
| `SOTTO_EVAL_DATA_DIR` | orchestrator | orchestrator | Optional. The directory holding the packaged evaluation data (`comparison/v1/comparison.json`), which names the recommended model and each model's verdict. Unset, the server reads the `eval/` directory beside its source tree, which exists only in a source checkout or an editable install; any other install sets this, or the server logs a warning, falls back to the incumbent recommended model, and reports every model as not evaluated. Every shipped deployment sets it: the mac-app supervisor points it at `Contents/Resources/EvalData` inside the running app bundle (staged by `package.sh`), and the container image sets `/app/eval`. The server logs at startup which directory it read the comparison from, or warns that it found none. Not a secret. |
| `SOTTO_EMBED_MODEL` | orchestrator | orchestrator | Embedding model tag used to vectorize files and memories for RAG. UNVERIFIED tag (out of #91 scope; the design recommends EmbeddingGemma 300M, see memory.md). |

The model in use resolves in this order on every turn: the app pick in `SOTTO_MODEL_PREFS_FILE`, then `SOTTO_MODEL`, then the packaged recommended model (api.md section 6.1). The server pins it at startup; a model that will not load is a warning naming the `ollama pull` command, and turns fail with the backend error until it is pulled. Backend (llama.cpp/GGUF vs MLX) is not a separate setting: Ollama picks it from the tag's format.

The per-tier and router variables were removed in #418 (`SOTTO_MODEL_FAST`, `SOTTO_MODEL_QUALITY`, `SOTTO_MODEL_EDGE`, `SOTTO_MODEL_TAG`, and the three `SOTTO_ROUTER_*` knobs); a deployment that still sets one gets a startup warning naming it, and the value is ignored. The phone's offline model is not a server setting: it is a constant in the app (`EdgeModel.DEFAULT_TAG`, `gemma4:e4b`).

### 4.4 Speech services

| Variable | Owner | Consumers | Contract |
| --- | --- | --- | --- |
| `SOTTO_STT_HOST` | orchestrator | orchestrator | Name the compose files use for the speech-to-text base URL (whisper.cpp server in the Linux/container path). `load_stt_config` reads it as an alias of `SOTTO_STT_URL` and uses it only when `SOTTO_STT_URL` is unset. Port `8001` matches both compose files. |
| `SOTTO_STT_MODEL` | orchestrator | orchestrator | STT model identifier. Default `parakeet-tdt-0.6b-v2` (Parakeet TDT 0.6B v2, English) on the Mac; whisper Large V3 Turbo in containers. This is also the orchestrator's built-in default. |
| `SOTTO_STT_FALLBACK_URL` | orchestrator | orchestrator | Base URL of the whisper.cpp switchover recognizer. Empty (the default) leaves a single primary in the path; setting it arms the reactive failover (`FallbackSttClient`), where a turn tries the primary and fails over only when it is unavailable. Used on the Mac to keep a whisper.cpp standby behind native Parakeet. |
| `SOTTO_STT_FALLBACK_MODEL` | orchestrator | orchestrator | STT model tag for the fallback recognizer. Default `whisper-large-v3-turbo`, placeholder-safe. Only consulted when `SOTTO_STT_FALLBACK_URL` is set. |
| `SOTTO_STT_URL` | orchestrator | orchestrator | The recognizer base URL (`load_stt_config`). Default `http://127.0.0.1:8001`, the loopback port of the Mac recognizer service. Wins over `SOTTO_STT_HOST`, the name the compose files set. |
| `SOTTO_STT_STREAM` | orchestrator | orchestrator | Whether a raw uplink body (`audio/ogg; codecs=opus` or `audio/L16`) is streamed through to the recognizer as it arrives (`audio.md` section 12.2). Default on. `0`, `false`, `no` or `off` buffers the body and sends multipart, for a primary that takes multipart only; both compose files set `0` because their recognizer is whisper.cpp. It also turns `stt_available` in `GET /health/ready` off. |
| `SOTTO_TTS_HOST` | orchestrator | orchestrator | Base URL of Kokoro-FastAPI. The orchestrator calls its streaming OpenAI-compatible `/v1/audio/speech`. Port `8880` matches both compose files. |
| `SOTTO_TTS_VOICE` | orchestrator | orchestrator | Default Kokoro voice id (for example `af_heart`). The app may override per request; this is the server default. |

#### Mac recognizer service (Parakeet TDT 0.6B v2)

The Mac recognizer service (`docs/specs/audio.md` section 12, `server/stt/CLAUDE.md`) is a supervised loopback service that the orchestrator calls over `SOTTO_STT_URL` and `SOTTO_STT_MODEL` above. Its own settings are the `SOTTO_RECOGNIZER_*` variables below, read once at start by `python -m recognizer`. Defaults and behavior come from the approved design (`docs/superpowers/specs/2026-12-15-mac-stt-design.md`, section 5.8).

| Variable | Default | Contract |
| --- | --- | --- |
| (bind address) | `127.0.0.1`, not configurable | Loopback only. The orchestrator is the only caller and `enforce_peer_header` stays in force. Nothing is exposed to the internet. |
| `SOTTO_RECOGNIZER_PORT` | `8001` | Port the service binds. Matches the default `SOTTO_STT_URL`. |
| `SOTTO_RECOGNIZER_MODEL_DIR` | unset (required) | Directory holding `encoder.int8.onnx`, `decoder.int8.onnx`, `joiner.int8.onnx` and `tokens.txt` of `sherpa-onnx-nemo-parakeet-tdt-0.6b-v2-int8` (about 634 MB on disk, about 1.7 to 2.2 GB resident). Lives under the app support directory, never in the app bundle. The Mac app downloads it when the owner enables the setting. Unset or missing, the service starts but answers `503 model_not_loaded`. |
| `SOTTO_RECOGNIZER_LIBOPUS` | unset | Path to the libopus shared library. Unset, the service looks next to its frozen executable (where the Mac app bundle ships it), then on the system library path. If this is set and the file does not load, that is the error: no later step is tried. When nothing loads, the service starts but `/health` and Ogg Opus requests answer `503 libopus_unavailable`. It never downloads a library. |
| `SOTTO_RECOGNIZER_MODEL_TAG` | `parakeet-tdt-0.6b-v2` | The name echoed in the response `model` field. |
| `SOTTO_RECOGNIZER_THREADS` | `4` | Decode threads. One decode at a time. Eight threads oversubscribed the 12-core test Mac and produced tail spikes. |
| `SOTTO_RECOGNIZER_QUEUE_DEPTH` | `2` | Requests admitted at once (one decoding, the rest waiting or still uploading). A third gets `503` with `Retry-After`, and the phone falls back to its own text. |
| `SOTTO_RECOGNIZER_GAP_MS` | `300` | No speech-bearing packet for this long after speech triggers a cached decode (`audio.md` section 12.3). |
| `SOTTO_RECOGNIZER_MAX_AUDIO_S` | `30` | Hard cap of audio per request. Beyond it the service answers `413 audio_too_long`. |
| `SOTTO_RECOGNIZER_MIN_AUDIO_MS` | `100` | Shorter audio answers `422 audio_too_short`. |
| `SOTTO_RECOGNIZER_DTX_UPDATE_BYTES` | `2` | An Opus packet this size or smaller is a DTX update and never speech-bearing. |
| `SOTTO_RECOGNIZER_RMS_FLOOR` | `150` | int16 RMS a decoded packet must reach to be speech-bearing. |

The pinned SHA-256 of the model archive belongs to the Mac app's download step (the same pinned-hash practice as `fetch-sherpa-models.sh`), not to the service.

The service writes no audio file, temporary file, or log line containing audio or transcript text, and the logging rule of section 4.7 applies.

### 4.5 Bind addresses

| Variable | Owner | Consumers | Contract |
| --- | --- | --- | --- |
| `SOTTO_ORCH_HOST` | orchestrator | orchestrator | Interface the FastAPI app binds. Native default `127.0.0.1`: there is no public surface, the iroh sidecar is the only remote path in. Containers set `0.0.0.0` so the published port reaches the service. Never bind a Mac native run to `0.0.0.0` in the default posture. |
| `SOTTO_ORCH_PORT` | orchestrator | orchestrator | Port the FastAPI app binds. Default `8000`, matching the `8000:8000` mapping in both compose files. |
| `SOTTO_IROH_BIND_PORT` | sidecar | sidecar | UDP port the sidecar binds for QUIC. `0` means ephemeral, which is correct for the default direct-or-relay posture. Set a fixed port only if you are forwarding it for the directly-reachable posture (transport.md 6.4), so the forwarded port stays stable. |

`SOTTO_STT_HOST` and `SOTTO_TTS_HOST` double as the bind contract for those services in the compose files (the published ports must match the URLs the orchestrator dials).

### 4.6 iroh sidecar and trust

| Variable | Owner | Consumers | Contract |
| --- | --- | --- | --- |
| `SOTTO_SIDECAR_SOCKET` | sidecar | sidecar, orchestrator, mac-app | Path to the local IPC socket the sidecar listens on. On macOS and Linux this is a Unix domain socket. All local clients (orchestrator, mac-app, and on the phone the app's own sidecar copy) connect here. See Section 7. |
| `SOTTO_SIDECAR_STATE_DIR` | sidecar | sidecar | Directory holding sidecar state. The secret key and trust store default to `node.key` and `trust.json` within it unless their own paths are set. |
| `SOTTO_SIDECAR_BACKEND` | sidecar | sidecar | `host:port` the `listen` side bridges an accepted peer tunnel to, which is the orchestrator's loopback address. Default `127.0.0.1:8000`, matching `SOTTO_ORCH_HOST`/`SOTTO_ORCH_PORT`. Move the orchestrator's port and this must move with it, or trusted peer streams are forwarded to a closed port while every local health check still reads green. |
| `SOTTO_IROH_SECRET_KEY_FILE` | sidecar | sidecar | Path to the file holding the sidecar's iroh identity secret key (Ed25519). SECRET. Defaults to `<SOTTO_SIDECAR_STATE_DIR>/node.key`. Created on first run if absent, written `0600`; the sidecar refuses to start if an existing key file is not owner-only. The public key derived from it is this peer's address. Never committed, never logged. See Section 5. |
| `SOTTO_TRUST_STORE` | sidecar | sidecar | Path to the peer public-key allowlist, a JSON file the sidecar manages. Defaults to `<SOTTO_SIDECAR_STATE_DIR>/trust.json`. App-layer auth is peer identity: the sidecar accepts an inbound connection only if the dialing peer's public key is present and not revoked. See Section 6. |
| `SOTTO_IROH_ALPN` | sidecar | sidecar | ALPN protocol string both peers must present to establish a connection. Default `sotto/data/1`. Increment the version suffix on any breaking change to the data-plane stream framing so mismatched builds fail to connect rather than misbehave. |
| `SOTTO_IROH_RELAY_URL` | sidecar | sidecar | URL of the relay used only when two peers cannot punch a direct path. Empty means use the default n0 community relays. Set to your self-hosted `iroh-relay` (public IP, DNS name, ACME TLS) to keep all fallback traffic on infrastructure you own. Relays forward ciphertext only. |
| `SOTTO_IROH_PUBLIC_ADDRS` | sidecar | sidecar | Optional. Comma-separated `host:port` addresses at which the Mac is publicly reachable (dynamic DNS plus a forwarded UDP port, or a public IP). The sidecar advertises them in `node.info` and the pairing ticket so a dialer connects directly with no relay. Empty keeps the default outbound-only, no-public-endpoint posture. Enables the directly-reachable posture (transport.md 6.4); firewall to this one port and harden per that section. |

### 4.7 Logging

| Variable | Owner | Consumers | Contract |
| --- | --- | --- | --- |
| `SOTTO_LOG_LEVEL` | shared | orchestrator, sidecar | Log verbosity, one of `trace`, `debug`, `info`, `warn`, `error`. Default `info`. The orchestrator maps this onto the Python logging levels (`trace` collapses to `debug`); the Rust sidecar maps it onto `tracing` / `RUST_LOG`. Secrets and raw audio must never be logged at any level. |

### 4.8 Tool audit retention and privacy

| Variable | Owner | Consumers | Contract |
| --- | --- | --- | --- |
| `SOTTO_AUDIT_RETENTION` | orchestrator | orchestrator | The audit trail's lifetime (tools.md section 7.4). `off` (default) records nothing: the dispatch loop and caps handler skip the append entirely, the privacy-maximal stance. A duration (`30m`, `24h`, `14d`, a positive integer with a minute/hour/day unit) keeps records younger than the window and runs a background sweeper to expire the rest. `indefinite` keeps a complete history and never sweeps. A malformed value fails startup rather than silently defaulting to off. |
| `SOTTO_AUDIT_DEBUG` | orchestrator | orchestrator, mac-app, app | Audit debug mode (tools.md section 7.4). Off by default: an invocation record keeps metadata only, with the argument *values* dropped to null (for a messaging tool, the number and the message body). On, it records the full validated arguments (potential PII). It is an active state, not a silent flag: while it is on and a window is recording, the orchestrator logs a warning at startup and `GET /v1/audit/status` reports `recording_argument_content: true`, so the app can surface that the trail is knowingly keeping PII. |

The owner drives the trail over the peer-authenticated data plane: `GET /v1/audit/status` (posture), `GET /v1/audit/export` (a local dump of both record kinds before clearing), and `POST /v1/audit/clear` (an all-or-nothing clear). There is no per-record delete: the trail is append-only and only these whole-trail lifetime controls exist (tools.md section 7.4).

### 4.9 Tool dispatch and web search

| Variable | Owner | Consumers | Contract |
| --- | --- | --- | --- |
| `SOTTO_TOOLS_ENABLED` | orchestrator | orchestrator, mac-app | Whether a turn can call tools at all. Truthy (`1`/`true`/`yes`/`on`) turns dispatch on; the orchestrator's own default is **off**, in which case every tool is catalog-only (named to the model as unavailable, never callable), so every deployment that wants tools must set it. Every shipped deployment does: both Compose stacks set `1` on the orchestrator, the `deploy/mac-mini` launchd template exports `1` (override with `SOTTO_TOOLS_ENABLED` in `sotto-mini.env`), and the mac-app exports `1` unless the Settings "Let the brain call tools" switch is off (`ServiceConfiguration.toolsEnabled`, default on, absent from an older saved configuration). Which tools a turn actually gets is still the `tool_policy` resolution of tools.md 4.2, off by default per tool. |
| `SOTTO_RESIDENCY_INTERVAL_S` / `SOTTO_RESIDENCY_HOLDOFF_S` / `SOTTO_KEEPWARM_INTERVAL_S` | orchestrator | orchestrator | The residency watchdog (agent-loop.md 7.3). Every `INTERVAL_S` seconds (default `60`, `0` turns it off) a low-priority background job reads `/api/ps`; when the served model is absent it loads it again and anchors the prompt, so another Ollama client's eviction does not cost the next voice turn a runner load plus a cold read. It holds off while any other model was first seen resident by a check less than `HOLDOFF_S` seconds ago (default `600`; up to one interval longer than the model's true residency), never unloads anything itself, and does nothing while the store is locked or the autobump tool has the agents stopped. When the model is resident, the same job sends the anchored prompt again once it is `KEEPWARM_INTERVAL_S` seconds old (default `60`, `0` turns it off), because the runner drops its prompt cache while idle under memory pressure; it is under a second when the cache survived and restores it when it did not. Each time an anchor takes over 5 seconds (the cache had been dropped) the next keep-warm wait doubles, up to 8 times `KEEPWARM_INTERVAL_S`, and one content-free INFO line records each back-off decision; a fast anchor resets it. A missing, non-numeric or negative value falls back to the default. |
| `SOTTO_SEARXNG_URL` | orchestrator | orchestrator, mac-app | The SearXNG instance behind `web_search` (tools.md). Unset or empty means no search backend, and `web_search` is withheld from the model in both tiers, and `GET /v1/tools` reports `unavailable_reason: "no_search_backend"` for it. The mac-app exports it only when its "Web search (SearXNG URL)" setting is non-empty; `deploy/mac-mini` renders it from `SOTTO_SEARXNG_URL` in `sotto-mini.env` and leaves the key out of the plist when it is empty (the value is escaped for both sed and XML); both Compose stacks pass `${SOTTO_SEARXNG_URL:-}` through from the shell or a git-ignored `.env`, where an empty value is read as unset. |

`deploy/searxng/` is the instance to point `SOTTO_SEARXNG_URL` at (`http://127.0.0.1:8888`). While the mac-app's web search setting is empty, the app probes that address and saves the URL into the setting when a working SearXNG answers; it never overwrites a URL already set. Its Compose file publishes only `127.0.0.1:8888`, pins the image by exact tag, and reads two secrets, `SEARXNG_SECRET` and `MOJEEK_API_KEY`, from a git-ignored `deploy/searxng/searxng.env` the operator creates (the README gives the commands); the committed `settings.yml` refers to the first as `${SEARXNG_SECRET}` and holds no key, and the Mojeek engine reads the second from the environment only. With no key the engine stays registered and raises on each search, so SearXNG lists `mojeekapi` in `unresponsive_engines` and `web_search` returns `unavailable` / `search_blocked` when nothing else answers. The instance runs three engines only (the official Mojeek Search API through `deploy/searxng/engines/mojeekapi.py`, Wikipedia, and the Open-Meteo weather engine, no Google or Bing; the scraped DuckDuckGo, Brave and Mojeek engines are bot-blocked and not run), serves `format=json`, and is not a public instance. Its queries leave through the host's network route, so they follow the owner's VPN when one is up; nothing is exposed to the internet. The container runs as uid 977 with all capabilities dropped and `TZ=UTC`; the weather engine's timeout is 6 s (a cold lookup measured over 3 s through a VPN exit). The orchestrator's `SearxngBackend` returns SearXNG's `answers` and `infoboxes` ahead of the ordinary results. For a weather question it also asks the weather engine for the bare place name (`engines=openmeteo`, up to three spellings, within a 4 s budget that runs alongside the main query), since that engine's geocoder resolves only a place name and sits outside the general category. SearXNG stamps forecast hours in container time, so the snippet converts them from UTC to the place's own time zone.

## 5. Where secrets live, and what counts as one

The guiding rule: nothing secret is ever committed, ever printed in logs, or ever placed in `docs/` (the Pages site is world-readable even though the repo is private).

What is secret in sotto:

- The iroh identity secret key, the Ed25519 private key at `SOTTO_IROH_SECRET_KEY_FILE`. This is the only true cryptographic secret on the server. It is the device's identity; anyone holding it can impersonate the peer.
- The Postgres password embedded in `DATABASE_URL` when the container variant is used.
- `SOTTO_OLLAMA_API_KEY` only when a user opts into it (it is empty by default). It is an optional outbound credential, handled like any secret: `.env` only, never committed, never logged.
- The mac-app distribution-signing material, used only when building a signed, notarized `.dmg` (`mac-app/scripts/package.sh`, runbook in `mac-app/README.md`). None of it is sotto runtime config; it is the maintainer's Apple credentials, secret by the same rule and never committed:
  - The Developer ID Application certificate and its private key. These live in the login keychain of the Mac that runs the build; `SOTTO_CODESIGN_IDENTITY` names which identity to use, and the name itself is not secret, but the private key it resolves to is.
  - The App Store Connect API key for notarization: the `.p8` key file (`SOTTO_NOTARY_KEY` points at its path), plus the Key ID (`SOTTO_NOTARY_KEY_ID`) and Issuer ID (`SOTTO_NOTARY_ISSUER`). Apple issues the `.p8` once and never re-downloads it, so it is kept outside the repo (for example under `~/Library/Application Support/SOTTO/` or a password manager). The Key ID and Issuer ID are low-sensitivity identifiers but travel with the key, so treat the set as one secret. All three are set together or not at all: with none set, `package.sh` signs without notarizing; a real Developer ID build that is not notarized is blocked by Gatekeeper off the build Mac.
- The Android release keystore and its passphrase, used only to sign the release APK (`app/scripts/sign-apk.sh`, runbook in `mac-app/README.md`). The keystore (`SOTTO_ANDROID_KEYSTORE`) and the mode 600 file holding its passphrase (`SOTTO_ANDROID_KEYSTORE_PASS_FILE`, optionally `SOTTO_ANDROID_KEY_PASS_FILE`) live on the release runner under `~/.config/sotto/`, never in the repo or in GitHub secrets. The passphrase is read by `apksigner` from the file, never from a command line or the log. The alias is not secret. `ANDROID_HOME`, `ANDROID_SDK_ROOT` and `JAVA_HOME` sit in the same `release.env` and are plain paths. Losing the keystore means installed phones cannot update, so back it up offline. The signing certificate SHA-256 is public by design: it is how a stranger verifies the APK.

A third category, between the two, is **sensitive data that is not a committed secret**: the canonical store file (`DATABASE_URL`) and the `SOTTO_STORE_KEY` bring-up override. The store file holds the user's chats, projects, memory, tool-audit trail, and permission grants; when `SOTTO_STORE_ENCRYPTION` is off (the default) those are plaintext, and even when it is on the file is not something to hand around. It carries no key material, so it is not a Section 5 committed secret (it is git-ignored data, not `.env`), but it must be protected by owner-only file permissions and, where the operator chooses, a mounted encrypted volume (Section 8.1) and sotto's own at-rest encryption (Section 8.2). `SOTTO_STORE_KEY`, when set, is the AES session key in the clear and is a full secret by the rule above: `.env` only, never committed, never logged.

What is NOT secret and is therefore safe to commit or display:

- Peer public keys (the trust store contents). Public keys are public by construction.
- Model tags, host URLs, bind addresses, ALPN, relay URL, log level.
- The entire `.env.example`.

Storage and handling:

- The secret key file is created by the sidecar on first run if it does not exist, written with `0600` permissions, owner-only. The sidecar refuses to start if the file exists with looser permissions.
- In the native macOS deployment, default secret and config paths resolve under the mac-app's application support directory (for example `~/Library/Application Support/SOTTO/`), with the socket under a per-user runtime location. The mac-app sets the absolute paths in the environment it hands the orchestrator and sidecar; the relative defaults in `.env.example` are for the container and bare-metal cases.
- In containers, mount the secret key from a path outside the image (a bind mount or a Docker/Compose secret), never bake it into a layer. Provide `DATABASE_URL` for the Postgres service through the environment or a Compose secret, not a committed file.
- `.gitignore` already excludes `.env*`. Add `secrets/` and `run/` to it before either directory is first created so a stray key or socket cannot be staged. Do not `git add -f` anything under those paths.

sotto requires no bearer token or API key for its own auth, and never validates one on its inbound surface. Because the Mac exposes no public endpoint and the only remote path is an authenticated iroh connection, app-layer auth is the peer's public key (Section 6). Do not add an inbound token scheme to the orchestrator's HTTP surface; it would add a secret to manage for no security gain.

The one permitted token is outbound and optional: `SOTTO_OLLAMA_API_KEY` (Section 4.1), empty by default. A user who chooses to place an authenticating gateway in front of their own Ollama (for example the self-hosted ollama-admin observable proxy, for usage metrics) can set it so the orchestrator sends `Authorization: Bearer` on its backend calls. It is strictly opt-in, off by default, lives only in `.env`, and changes nothing about sotto's own auth posture. It is not an inbound auth scheme, and the default zero-config posture remains token-free.

## 6. The trust store: peer public-key allowlist

Authentication is peer identity. The Mac's sidecar accepts an inbound iroh connection only if the remote peer's public key appears in the trust store at `SOTTO_TRUST_STORE`. There is no other gate, and there does not need to be one.

File format (`config/trust.json`):

- A versioned JSON document the sidecar owns: `{"version": 1, "peers": [...]}`, with peers sorted by `node_id` for stable diffs.
- Each peer carries its `node_id` (the iroh public key as lowercase hex, the same value the endpoint reports as its id), a human `label`, the `role` and `added_via` method recorded at pairing, an `added_at` timestamp, and a `revoked` flag with optional `revoked_at`. A peer is admitted only if present and not revoked, so revocation is durable state rather than a deletion.
- Public keys are not secret; this file may be backed up. The sidecar loads it at startup and rewrites it atomically (`0600`) on any trust change (for example a `trust.revoke` over the control socket).

Example `trust.json`:

```json
{
  "version": 1,
  "peers": [
    {
      "node_id": "ee2a1c0b9f7d4e3a8c6b5d4f3e2a1b0c9d8e7f6a5b4c3d2e1f0a9b8c7d6e5f4a",
      "label": "Owner's phone (GrapheneOS)",
      "role": "dialer",
      "added_at": 1751155200,
      "added_via": "pair-sas-v1",
      "revoked": false,
      "revoked_at": null
    }
  ]
}
```

Pairing flow (informative, so both sides build compatible setup UX):

1. During first-run setup the app displays its own peer public key (and the user can copy or QR it).
2. The operator adds that key to the Mac's trust store (the mac-app offers a paste or scan field that records a labeled peer entry).
3. The app is told the Mac's peer public key (scanned or pasted from the mac-app), which it pins. From then on the app dials the Mac by that key and the Mac admits the app by its key. Mutual, no shared secret, no coordinator.

The phone keeps the symmetric setting (the pinned Mac key) in DataStore rather than a trust-store file, since a phone trusts exactly one Mac.

## 7. The iroh sidecar socket contract

One Rust daemon implements iroh for every platform. Each host process talks to its local sidecar over the IPC socket at `SOTTO_SIDECAR_SOCKET` rather than linking iroh through per-language FFI. The sidecar owns the iroh `Endpoint` (identity from `SOTTO_IROH_SECRET_KEY_FILE`, ALPN from `SOTTO_IROH_ALPN`, relay from `SOTTO_IROH_RELAY_URL`) and relays application byte streams between the local socket and remote peers.

Transport of the local socket:

- macOS and Linux: a Unix domain socket at the configured path. Permissions `0600`, owner-only, since any local process on the socket can open peer connections.
- Android (the app's own sidecar copy): an app-private local socket inside the app sandbox. The path is app-internal and not set through `.env`; the app passes it to its embedded sidecar directly. The protocol framing below is identical across platforms so one Rust impl serves all of them.

Framing (fixes the shape so the Python, Swift, and Kotlin clients agree):

- The client opens the socket and sends a single line of newline-terminated JSON as a control request. The sidecar replies with one line of newline-terminated JSON.
- After a successful `dial` or `accept`, the connection switches to raw bidirectional bytes for that peer stream until either side closes. The orchestrator's OpenAI-compatible HTTP/SSE traffic rides inside that raw byte stream, so the sidecar never parses application payloads.

Example control exchange. Orchestrator asks the sidecar to dial the Mac peer:

```json
{"op":"dial","peer":"ee2a1c0b9f7d4e3a8c6b5d4f3e2a1b0c9d8e7f6a5b4c3d2e1f0a9b8c7d6e5f4a","alpn":"sotto/data/1"}
```

Sidecar reply on success (then the socket becomes the raw stream to that peer):

```json
{"ok":true,"stream_id":"s_01J9","path":"direct","remote":"ee2a1c0b...d6e5f4a"}
```

Sidecar reply when the peer is not trusted or unreachable:

```json
{"ok":false,"error":"peer_not_trusted","detail":"public key not in trust store"}
```

Inbound side. The Mac sidecar accepts a connection, checks the trust store, and surfaces an accepted stream to the orchestrator the same way (`{"op":"accept", ...}` long-poll, replied with an `{"ok":true,"path":"relay","remote":"..."}` line, then raw bytes). A connection whose peer key is absent from the trust store is dropped before any stream reaches the orchestrator and is logged at `warn` as `peer_not_trusted` with the rejected key.

This keeps the security decision (trust) and the transport (iroh) entirely inside one audited Rust binary; the language-specific clients only ever speak this small JSON-then-bytes protocol.

## 8. The `DATABASE_URL` contract

`DATABASE_URL` selects the `ChatStore` backend behind the interface in `server/orchestrator/src/orchestrator/store.py`. Two backends are first-class:

- SQLite, the default and native store: `sqlite+aiosqlite:///./data/sotto.db`. Vector search for RAG uses the `sqlite-vec` extension loaded into the connection.
- Postgres, the container variant: `postgresql+asyncpg://sotto:sotto@db:5432/sotto`. Vector search uses the `pgvector` extension.

Contract both implementations must satisfy:

- Both implement the same `ChatStore` abstract interface. A shared `ChatStore` contract test suite runs against both backends and must pass for each. Neither backend may add behavior the other lacks; the interface is the contract, the URL only chooses the engine.
- The scheme prefix is authoritative. `sqlite` selects the SQLite implementation and its migration head; `postgresql` selects the Postgres implementation. An unrecognized scheme is a startup error.
- Schema is managed by Alembic. Migrations live under `server/orchestrator/` and run before the service serves traffic (`alembic upgrade head`). Migrations must be written to apply cleanly on both engines, or be guarded per-dialect where the engines genuinely differ (for example the vector column type: `sqlite-vec` virtual table versus `pgvector` `vector` column).
- The SQLite file path is created if missing, including parent directories, unless fail-closed startup is armed (Section 8.1). The default `./data/` directory is git-ignored data, never committed.
- When `DATABASE_URL` carries a Postgres password it is a secret (Section 5); supply it through the environment or a Compose secret, never a committed file.

### 8.1 Fail-closed store startup

The store is one SQLite file selected by `DATABASE_URL`. By default the orchestrator creates it (and its parent directory) on first run, which keeps a native install zero-config. That same create-if-missing behavior is a hazard once an operator relocates the store: if the store lives on a separate volume (for example a dedicated encrypted APFS volume, machine-hardening tracked outside this spec) and that volume is not mounted at startup, silently creating an empty store on the boot disk is data loss, loss of protection, and divergence from the phone mirror.

`SOTTO_STORE_REQUIRE_EXISTING` is the config convention that distinguishes "first run, create it" from "store expected but missing, fail closed":

- Unset or falsey (the default): first-run behavior. The store and its parent directory are created if absent.
- Truthy (`1`, `true`, `yes`, `on`): the store is expected to already exist. Before any engine or migration runs, the orchestrator checks that the SQLite store file is present. If it is absent (the volume is not mounted), startup fails loudly with a clear message and a non-zero exit instead of creating an empty store.

The check is on the store file, not just its parent directory, so it fails closed on both supported deployments. macOS removes the mount point on eject, so an unmounted volume leaves the parent directory gone. A Linux mount point (the `deploy/compose.linux-nvidia.yml` path) is instead a persistent directory that still exists, empty, when nothing is mounted on it; a parent-directory check would wave that empty mount point through and recreate the store on the boot disk, so the file itself must be the signal. The consequence is that a first run is not performed with the flag armed: initialize the store once with the flag off (the zero-config default), then arm it. Postgres and in-memory URLs have no local file to guard, so the preflight is a no-op for them.

The guard lives in the migration runner, before the parent directory is created, so every store construction path (the chat, memory, audit, and sync stores each apply migrations) fails closed uniformly rather than the check sitting on one caller.

Relocating sotto's data onto an operator-controlled (for example encrypted) volume is supported by making the paths configurable, not by sotto managing the volume:

- The store path is `DATABASE_URL` (point the SQLite path at the mounted volume).
- Sidecar state, including the identity secret key and trust store, is `SOTTO_SIDECAR_STATE_DIR` (and the explicit `SOTTO_IROH_SECRET_KEY_FILE` / `SOTTO_TRUST_STORE` overrides).
- Model preferences are `SOTTO_MODEL_PREFS_FILE`; any other per-user state the mac-app owns follows the same rule: an absolute path under the chosen volume, set in the environment the mac-app hands the services.

Creating, mounting, and locking the volume itself is operator machine-hardening, out of scope for sotto (epic #309).

### 8.2 At-rest store encryption and the panic lock

Relocating the store onto an encrypted volume (Section 8.1) hardens the whole machine but is the operator's job, not sotto's. Independently of it, sotto client-side-encrypts its own store so the Mac holds only ciphertext for the sensitive columns, and the decryption key never rests on the Mac's disk. This defends the store's confidentiality even against root on a powered-off or locked box (threat-model.md section 4), which volume encryption alone does not once the volume is mounted.

Three knobs and one control plane govern it:

- `SOTTO_STORE_ENCRYPTION` (Section 4.2) turns field-level encryption on. When on, the sensitive columns are sealed with AES-256-GCM: each value carries a fresh 96-bit nonce and an authentication tag, stored as `sotto:enc:v1:` followed by the base64 of the nonce, ciphertext, and tag concatenated. GCM authenticates, so a wrong key or a tampered envelope fails loud rather than returning garbage. Off is the default and leaves an existing plaintext store untouched (identical DDL, no migration). The sync change-log payload (`sync_records.fields`) is sealed by the same switch, because it holds a copy of those same field values; the crypto boundary is the store's column edge, below sync, so a change is decrypted before it is framed onto `sotto/sync/1` and replication is unaffected (sync.md section 4.1).
- The **key source**. The canonical source is the paired phone, which supplies the 32-byte session key per session over the authenticated transport; the orchestrator holds it in RAM only, never writes it to disk, and never logs it. `SOTTO_STORE_KEY` (Section 4.2) is the optional local/dev override for bringing the store up without the phone, and is a secret by the Section 5 rule. Encryption on with no key held is the valid, fail-closed **locked** state.
- The **panic trigger** is a control plane, not an env var: `POST /v1/lock` marks the orchestrator locked, then (in this order) bumps the sync epoch while the store is still reachable (sync.md section 8), drops the in-RAM key, and closes the store engines, all without a restart; `POST /v1/unlock` supplies the session key again. With encryption on, unlock first proves the offered key without holding it: it opens a sealed canary (one row of the chat database table `store_canary`, a fixed plaintext sealed under the session key), and a key that does not open it is `409 key_mismatch` (`api.md` 9.1) with the orchestrator still locked, no key held, and no epoch bump. A store with no canary (an install that predates it, or a first run) proves the key against the store's real sealed values first: the newest and the oldest few values from every sealed column (chat, notes, memory, audit, grants and sync-log columns alike), accepting the key when any one opens and refusing it only when sealed values exist and none opens, so a store holding rows under an older key still adopts the current one. Only after that is the canary written; a store with no sealed value at all writes it on first unlock, and a wrong key can never write one. A canary that is not a well-formed envelope (damaged on disk), like a missing one, is replaced after the same any-one proof, by a compare-and-swap so a racing unlock that lost is held to the winner's canary; deleting the `store_canary` row is the manual recovery. Two racing first unlocks cannot both write (insert-if-absent), and the loser is held to the winner's canary. A failed canary write leaves the orchestrator locked and answers `500`. With encryption off, unlock never touches the canary. A `SOTTO_STORE_KEY` held at startup is checked against the canary: when the canary does not open under it (or is missing or damaged), the held key is not held when sealed rows exist and the same proof refuses it (past a well-formed canary that fails, it must open every sampled row; past a missing or non-envelope one, it must open at least one), the Mac stays locked until a delivery, and a warning with no key material is logged. With no sealed row there is nothing to prove against and the key is kept. A keyless `POST /v1/unlock` does the same for a held key and answers `400 key_required`. A well-formed canary whose body is corrupted does not read as a wrong key while the key opens at least one and every sampled sealed row: unlock then repairs the canary as it does a damaged one (never during a rotation), and startup keeps the key. A canary that authenticates under the key vouches for it whatever it decrypts to, at unlock and at startup alike. A store mixing rows under two keys is decided by its canary, so a retired key is refused. When no key opens a corrupted canary plus every sampled row (a store mixing two keys, or one damaged row), both keys answer `409`; the recovery is deleting the `store_canary` row, then unlocking with the current key first, because adoption would also accept the retired key. `POST /v1/rotate-key` on a corrupted canary answers `500 rotation_failed`; unlock with the current key once to repair it, then rotate. The canary is not exposed through any REST route or the sync log, and it is stored as plain text so it reads while locked. While locked, only the lock control plane and the health probes (`/health`, `/health/ready`, which report the locked state) stay reachable; every other request is refused `503 orchestrator_locked`. The control plane is owned by the local supervisor (the mac-app, or an OS-level panic script that can call the same route). An OS-level panic script and a dead-man cable are operator machine-hardening (epic #309), out of scope here; they trigger this lock rather than replace it.

**Key rotation** (`POST /v1/rotate-key`, `api.md` 9.3) replaces the store key without a restart. The caller proves it holds the current key (`old_key` compared in constant time with the key in RAM). One database transaction then decrypts every sealed value with the old key and seals it with the new one, for every sealed column derived from the model metadata (so a future sealed column is rotated automatically), and rewrites the canary. Values that are not well-formed envelopes (legacy plaintext) are left as they are, and a well-formed envelope that does not open under the old key (sealed under a third key) fails the rotation. Before the commit every rewritten value is read back and opened under the new key, per-column counts and a digest of every plaintext (with its row key) are compared with those taken before the rewrite, and the canary is opened under the new key; any failure rolls the whole transaction back and leaves the store untouched. While it runs, the sync acceptor and background model work are paused, requests already in flight are waited for (up to 30 s), then detached sync writes and every tracked store thread, which stays tracked until the thread ends even when its request was cancelled (up to 10 s; either timeout answers `503 busy_retry` and changes nothing), and every other non-control path answers `503 rotation_in_progress`. Only after that quiesce does sealing under the old key become refused, so a straggler write fails loudly and retryably instead of committing a value the new key cannot open; the refusal is lifted in the same step that switches the key, and on every failure path. `/v1/unlock` answers `409 rotation_in_progress` for the whole window, and for an unlock that proved its key before the commit, so the old key can never be held again over the new store. A panic lock during the quiesce or the drain stops the rotation before it copies or reads anything (`503 orchestrator_locked`). The commit is the point of no return: the process key switches to the new key straight away, then the sync epoch is bumped so the phone full-resyncs (skipped when a panic lock landed after the commit, since the unlock bumps; a failed bump is logged, and the answer is still `200`, since the store is rotated and the phone must promote its key). A panic lock that lands before the commit aborts and rolls back; one that lands after it leaves the Mac locked and the next unlock must use the new key. All durable stores (chat, memory, audit, sync) share one `DATABASE_URL`, so one transaction covers them.

On SQLite, before the transaction starts, the store file is copied with `VACUUM INTO` to `<store>.pre-rotation` (mode `0600`, written under a temporary name and moved into place). That copy is sealed with the OLD key, so it must never outlive a proven rotation: it is deleted by `POST /v1/rotate-key/confirm` (`api.md` 9.3.1: the phone proves the new key, the Mac stays unlocked) or by the first successful unlock with the new key (the live canary opens under either), including after a restart, since the file itself is the pending state. If neither comes the copy stays, and a warning naming it is logged on every start. Recovery is the owner's choice: confirm or unlock with the new key (deletes it), or restore the store from the copy and discard the new key. A failed rotation removes the copy it just made; a delete that fails is logged at error level and never undoes the unlock. Only the exact `.pre-rotation` path is ever deleted, and never through a symlink. Postgres has no copy and relies on the transaction alone. The first live rotation waits for a fresh `deploy/mac-mini/backup.sh` run. Any unlock with the new key (a restart, a lock, the phone's delivery) deletes the copy before the new key has a backup if the phone has not confirmed, so until the new key is backed up the phone's Keystore holds the only key. A second phone keeps the old key after phone A rotates and fails closed with `key_mismatch` until it restores the new key from A's backup.

Recall stays off under encryption: the `memory_vec` embeddings are derived from plaintext and leak meaning even though the source rows are ciphertext, so running with `SOTTO_STORE_ENCRYPTION` on and `SOTTO_MEMORY_ENABLED` on is a startup error until the vector index itself is encrypted (memory.md section 4, threat-model.md section 4). Memory is off by default, so the safe posture is also the zero-config one.

The store **file itself is now sensitive**, not merely local. When encryption is on it holds ciphertext the phone-held key opens, which is the strongest posture. When encryption is off (the default) the same file holds plaintext chats, projects, memory, the tool-audit trail, and permission grants, so treat the store path as sensitive data to be protected by file permissions and, where the operator wants it, a mounted encrypted volume (Section 8.1). It is still not a committed secret in the Section 5 sense (no key material lives in it), but it is not safe to hand around either.

## 9. App-side mapping (on-device preferences, not `.env`)

The Kotlin app is configured at first-run setup and on its settings screen. For the two sides to interoperate, these app settings correspond to server variables:

| App setting | Server counterpart | Notes |
| --- | --- | --- |
| Mac peer public key (pinned) | the public key derived from `SOTTO_IROH_SECRET_KEY_FILE` | The app dials this key. The operator reads it from the mac-app. |
| App peer public key (shown to operator) | an entry in `SOTTO_TRUST_STORE` | The operator adds it to the Mac's trust store. |
| ALPN | `SOTTO_IROH_ALPN` | Must match exactly or no connection forms. Default `sotto/data/1`. |
| Relay URL (settings, optional) | `SOTTO_IROH_RELAY_URL` | App and Mac should agree on the relay (or both use defaults). The app applies it as a dial hint on the Mac's `NodeAddr`, replacing the relay the pairing ticket advertised; it does not reconfigure the phone's own endpoint relays. |
| Model picker | `SOTTO_MODEL_PREFS_FILE` (via `POST /v1/models/active`) | The app picks the one server model for every chat; the server persists the pick and it wins over `SOTTO_MODEL`. |
| Voice | `SOTTO_TTS_VOICE` | App may override the server default per request. |
| On-device fallback model | none | A constant in the app (`EdgeModel.DEFAULT_TAG`, `gemma4:e4b`); not a server concern. |

The app never reads `.env` and never holds the Mac's secret key. It holds only public keys and its own iroh identity.

Storage mechanism: the tool-enablement mirror uses Preferences DataStore, and the settings whose value must be read synchronously while the first frame composes (the theme, the message text size, the voice defaults, the onboarding-complete flag, the relay override) use `SharedPreferences`. Both are private to the app; the choice is about read timing, not about what is stored. Earlier drafts of this section said DataStore for everything, which the app never matched.

## 10. Alignment with the compose files

The values in `.env.example` are chosen to match what the two compose files already do. This table is the alignment contract; a change to either compose file or to this spec must update the other in the same change.

| Variable | `server/docker-compose.yml` (Mac-friendly) | `deploy/compose.linux-nvidia.yml` (full GPU) | Native macOS (mac-app) |
| --- | --- | --- | --- |
| `OLLAMA_HOST` | `http://host.docker.internal:11434` | `http://ollama:11434` | `http://127.0.0.1:11434` |
| `DATABASE_URL` | Postgres via the `db` service | Postgres via the `db` service | SQLite at `./data/sotto.db` |
| `SOTTO_ORCH_HOST` / `SOTTO_ORCH_PORT` | `0.0.0.0` / `8000`, published `8000:8000` | `0.0.0.0` / `8000`, published `8000:8000` | `127.0.0.1` / `8000` |
| `SOTTO_TTS_HOST` | `http://tts:8880`, published `8880:8880` | `http://tts:8880`, published `8880:8880` | `http://127.0.0.1:8880` |
| `SOTTO_STT_HOST` | `http://stt:8001`, published `8001:8001` | `http://stt:8001`, published `8001:8001` | Recognizer endpoint (the compose name; the code reads it as an alias of `SOTTO_STT_URL`) |
| `SOTTO_SIDECAR_SOCKET` | bind-mounted Unix socket | bind-mounted Unix socket | runtime dir under app support |
| `SOTTO_IROH_SECRET_KEY_FILE` | mounted secret, `0600` | mounted secret, `0600` | under app support, `0600` |
| `SOTTO_TRUST_STORE` | mounted config | mounted config | under app support |
| `SOTTO_TOOLS_ENABLED` / `SOTTO_SEARXNG_URL` | `1` / `${SOTTO_SEARXNG_URL:-}` | `1` / `${SOTTO_SEARXNG_URL:-}` | `1` (mac-app, mini plist) / unset unless configured |

Notes on the finalized state:

- The orchestrator service block in each stack sets the container-only values explicitly in `environment:` (`SOTTO_ORCH_HOST=0.0.0.0`, the service-name `SOTTO_TTS_HOST`/`SOTTO_STT_HOST`, `SOTTO_SIDECAR_SOCKET`, `DATABASE_URL`, and `OLLAMA_HOST`) and loads the remaining non-container knobs (`SOTTO_LOG_LEVEL`, model tags, sidecar settings) from an optional `.env` via `env_file`. The `env_file` is marked `required: false` so a fresh clone with no `.env` still boots on the Section 11 defaults, and the explicit `environment:` overrides always win over it.
- The `db` service is present in both stacks and `DATABASE_URL` points at it; the orchestrator waits on its health check before taking traffic. Both orchestrator services also carry a liveness `healthcheck` that probes `GET /health`.
- The sidecar is not a container service in the Mac-friendly compose; it runs natively (the mac-app supervises it) and the orchestrator reaches it over a bind-mounted socket directory (`./run` -> `/run/sotto`). In the Linux GPU stack the sidecar runs as its own container with the secret and trust store mounted read-only and the socket exposed on a shared `sidecar-run` volume; its Rust build context (`../sidecar`) gains a Dockerfile alongside the other build contexts (issue #79).

## 11. Defaults at a glance

A native macOS run with no `.env` present must boot in this posture:

- Datastore: SQLite at `./data/sotto.db`, plaintext (`SOTTO_STORE_ENCRYPTION` off), create-if-missing (`SOTTO_STORE_REQUIRE_EXISTING` off).
- Memory recall: off (`SOTTO_MEMORY_ENABLED` off), which is also the only posture compatible with at-rest encryption (Section 8.2).
- Orchestrator bind: `127.0.0.1:8000`, no public surface.
- Tool dispatch: off in a bare orchestrator (`SOTTO_TOOLS_ENABLED` unset), on in every shipped deployment (the mac-app, `deploy/mac-mini`, and both Compose stacks); no search backend (`SOTTO_SEARXNG_URL` unset), so `web_search` is withheld (Section 4.9).
- Speech: TTS at `http://127.0.0.1:8880`, STT at the loopback Parakeet service (`http://127.0.0.1:8001`).
- Sidecar: Unix socket at the runtime path, ephemeral QUIC port, default n0 relays, identity key created `0600` on first run.
- Trust store: empty (no peer admitted until the operator pairs a phone). An empty trust store is a valid, secure default, not an error.
- Logging: `info`, with secrets and audio never emitted.

## 12. Checkpoints and CI relationship

This spec is implemented across issues that each PR into a milestone/phase-N integration branch and auto-merge on a green gate, with one final PR per milestone to `main`. Implications for anyone changing configuration:

- The `ChatStore` contract test (Section 8) is part of the gate and must pass for both the SQLite and Postgres backends before any datastore-touching PR merges into its integration branch.
- A change to a variable name, default, or to `.env.example` must update this spec, both compose files, and the affected code in the same PR so the integration branch is never internally inconsistent.
- No PR may add a committed secret, a public bind in the native default posture, or a token-based auth scheme. Any of these is a gate failure by policy, not a style preference.

## 13. Model serving runbook (Mac mini)

The model is served by native Ollama (Metal) on the Mac mini, reached at the `OLLAMA_HOST` base URL. This is the real-hardware backing referenced by the `gpu`-marked tests and issue #25. The tag is the selected model (Section 4.3: the app pick, else `SOTTO_MODEL`, else the packaged recommended model), never hardcoded.

How serving is started and kept alive:

- Native Ollama runs as a launchd service (`brew services start ollama`), so it restarts on login and survives reboots. The mac-app supervisor owns this in the packaged build; on the mini today it is the brew service.
- Host value: `http://127.0.0.1:11434` in the native posture (loopback, no public surface). Containers reach host-native Ollama via `http://host.docker.internal:11434`; see Section 4.1 and Section 10.
- Pull the model once. On a fresh install that is the recommended tag (the `recommended` field of `GET /v1/models`, from the packaged `comparison.json`): `ollama pull <tag>`. Confirm with `ollama list` and `ollama ps` (the latter shows resident size and that the model is on the GPU).
- Verify serving end to end: `curl -sS $OLLAMA_HOST/v1/chat/completions -d '{"model":"gemma4:26b","messages":[{"role":"user","content":"ping"}],"stream":false}'` returns HTTP 200 with an OpenAI-shaped `choices[0].message.content`; the streaming variant emits `data:` chunks ending in `data: [DONE]`.

Measured on the Mac mini M4 Pro (48GB), `gemma4:26b`, default 32K context (rough numbers for #29 benchmarking and #92 host sizing, not a pinned SLO):

| Metric | Value |
| --- | --- |
| Resident memory (`ollama ps`) | ~17 GB, 100% GPU |
| Cold first token (after unload: load + first token) | ~2.4 s |
| Cold full short reply | ~5.3 s |
| Warm first token (TTFT) | ~0.37 s |
| Warm full short reply | ~2.7 s |

Notes:

- Gemma 4 emits reasoning tokens (a separate `reasoning` field on the OpenAI delta) before visible `content`. The agent loop must not speak the `reasoning` field (the design requires plain speech) and must budget for the extra tokens, or disable thinking for fast voice turns. See Decision Log #98.
- The `OllamaModelClient` that owns its transport uses a generous read timeout (not httpx's 5s default), since a real generation or a cold load routinely exceeds 5s; otherwise the stream aborts as `Completed("error")`.
- The model runs at Q4 (a 31B dense model is ~18 GB resident, the 26B MoE ~17 GB), so it fits beside Parakeet STT, Kokoro TTS, and macOS inside 48 GB. A larger quant of the 31B (q8_0 ~32 GB, bf16 ~63 GB) would break that budget.

