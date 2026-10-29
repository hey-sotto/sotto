# Sotto quickstart: the full stack from a clean machine

This takes you from a freshly cloned repository to a running Sotto server that a
paired phone can talk to over the private iroh link. It is the operator entry
point for the whole stack. For the transport link on its own (the Phase 0 iroh
tunnel and its smoke test), see [`bootstrap.md`](bootstrap.md); for running the
Python service alone during development, see
[`../server/orchestrator/README.md`](../server/orchestrator/README.md).

Pick the path that matches your hardware:

- **Mac (recommended, best experience):** the model engine runs natively on Metal
  and only the non-GPU services are containerized, because Docker on macOS cannot
  reach the Apple GPU. This is [Path A](#path-a-mac-native-engine--containers).
- **Linux with an NVIDIA card:** everything, including the model engine, runs in
  containers with the GPU passed through. This is
  [Path B](#path-b-linux--nvidia-fully-containerized).

Both paths speak the same configuration contract,
[`specs/config-and-secrets.md`](specs/config-and-secrets.md). When this guide and
that spec disagree, the spec wins; fix the spec and mirror it here in the same
change.

## 0. What you are standing up

The Sotto server is a small set of cooperating services on one home machine:

- the **orchestrator** (`server/orchestrator/`), the FastAPI brain that owns the
  agent loop and the chat, project, and memory store,
- the **model engine** (Ollama serving Gemma 4), reached over an OpenAI-compatible
  endpoint,
- **speech** services, Kokoro for text to speech (`tts`) and, off the Mac,
  whisper.cpp for speech to text (`stt`); on the Mac, Parakeet runs natively,
- the **iroh sidecar** (`sidecar/`), the one Rust daemon that owns the encrypted
  peer-to-peer link and admits only trusted phones by public key.

The phone (`app/`) is the microphone and the hands. It is set up separately once
the server is up; step 6 points you at pairing.

## 1. Prerequisites

Install these on the clean machine first.

- **git** and a clone of this repository:

  ```bash
  git clone https://github.com/doyled-it/sotto.git
  cd sotto
  ```

- **[uv](https://docs.astral.sh/uv/)** for the Python orchestrator (Python 3.13+ is
  fetched by uv if missing).
- **Docker** with Compose v2 (`docker compose`, not the legacy `docker-compose`).
- **Rust** (stable, via [rustup](https://rustup.rs/)) to build the `sotto-sidecar`
  transport daemon.
- **Ollama** for the model engine:
  [macOS native install](https://ollama.com/download) on Path A, or the bundled
  `ollama` container on Path B (nothing to install for Path B beyond the NVIDIA
  Container Toolkit).
- **Path B only:** an NVIDIA GPU and the NVIDIA Container Toolkit, so Compose can
  pass the card into containers.

## 2. Configure

All server configuration is environment variables with a committed template. Copy
it and edit your local copy; never commit the real `.env`.

Compose reads `.env` from the directory of the compose file you run, so put your
copy next to it: `server/.env` for Path A, `deploy/.env` for Path B. A native
orchestrator run reads `.env` from wherever you launch it.

```bash
cp server/.env.example server/.env      # Path A (or a native run from server/)
cp server/.env.example deploy/.env      # Path B (Linux + NVIDIA)
```

The defaults in [`server/.env.example`](../server/.env.example) already describe a
safe, local-only posture (loopback binds, SQLite store, default relays). The values
you are most likely to touch:

- `OLLAMA_HOST`: where the orchestrator reaches the model engine.
  `http://host.docker.internal:11434` for the Path A containers reaching host-native
  Ollama, `http://ollama:11434` for the in-container engine on Path B. A native
  (non-container) orchestrator run uses `http://127.0.0.1:11434`.
- `DATABASE_URL`: `sqlite+aiosqlite:///./data/sotto.db` for a native run;
  `postgresql+asyncpg://sotto:sotto@db:5432/sotto` for the container variant, which
  brings up a Postgres `db` service.
- `POSTGRES_PASSWORD`: required by both compose files for the `db` service. It is an
  interpolated secret, set it in your shell or your git-ignored `.env` (the one next
  to your compose file, per above), never in the committed template:

  ```bash
  echo "POSTGRES_PASSWORD=$(openssl rand -hex 16)" >> server/.env   # or deploy/.env
  ```

The one true secret on the server is the sidecar's iroh identity key
(`SOTTO_IROH_SECRET_KEY_FILE`). It is created for you on first run with `0600`
permissions; you never place it in `.env` or in `docs/`.

## 3. Pull the models

Sotto runs one model. Pull the recommended one (the `recommended` tag in
[`server/orchestrator/eval/comparison/v1/comparison.json`](../server/orchestrator/eval/comparison/v1/comparison.json))
and the embedding model once into whichever Ollama you are using. To run a different
model, pick it in either app, or set `SOTTO_MODEL` in
[`server/.env.example`](../server/.env.example).

Path A (native Ollama on the Mac):

```bash
ollama serve                      # if not already running as a service
ollama pull gemma4:31b-mlx        # the recommended model
ollama pull nomic-embed-text      # SOTTO_EMBED_MODEL, embeddings for RAG
ollama list                       # confirm both tags are present
```

Path B (the in-container engine): bring the stack up first (step 4) so the `ollama`
service exists, then pull into it:

```bash
docker compose -f deploy/compose.linux-nvidia.yml exec ollama \
  ollama pull gemma4:26b
docker compose -f deploy/compose.linux-nvidia.yml exec ollama \
  ollama pull nomic-embed-text
```

The in-container engine runs GGUF tags, not the MLX recommendation, so on this path
set `SOTTO_MODEL=gemma4:26b` for the orchestrator.

If the selected model is not pulled, the orchestrator still starts. It logs a warning
naming the `ollama pull` command, and turns fail until the model is there.

## 4. Bring up the services

### Path A: Mac, native engine + containers

With native Ollama running and the models pulled, start the non-GPU services. The
orchestrator, Kokoro TTS, whisper.cpp STT, and the Postgres store come up in
containers and reach host-native Ollama over `host.docker.internal`:

```bash
docker compose -f server/docker-compose.yml up -d
```

The best-experience Mac path replaces this compose invocation with the menu-bar
supervisor in [`mac-app/`](../mac-app/), a single `.app` that launches and watches
the native engine, Parakeet, Kokoro, the orchestrator, and the sidecar together.
Build a local bundle with `cd mac-app && make package`; see
[`mac-app/README.md`](../mac-app/README.md).

### Path B: Linux + NVIDIA, fully containerized

One command brings up everything, including the GPU-backed model engine:

```bash
POSTGRES_PASSWORD=... docker compose -f deploy/compose.linux-nvidia.yml up -d
```

Then pull the models into the `ollama` service as shown in step 3.

### Either path: the orchestrator alone (development)

To iterate on the Python service without containers:

```bash
cd server/orchestrator
uv sync --extra dev
uv run sotto-orchestrator          # serves on http://127.0.0.1:8000
```

## 5. Verify the server answers

Regardless of path, the orchestrator publishes an OpenAI-compatible surface on port
`8000`. Check liveness, then a real completion:

```bash
curl http://127.0.0.1:8000/health

curl http://127.0.0.1:8000/v1/chat/completions \
  -H "content-type: application/json" \
  -d '{"model": "sotto-fast", "messages": [{"role": "user", "content": "ping"}]}'
```

`/health` returns the service version; `/v1/chat/completions` returns an
OpenAI-shaped reply from the fast tier. The `model` field takes a client-facing
alias (`sotto-fast`, `sotto-quality`, or `sotto-auto` to let the router choose),
not a raw backend tag; the orchestrator resolves the alias to the pulled Gemma 4
tag. If the reply errors that the model tier is unavailable, re-check step 3.

## 6. Bring up the link and pair the phone

The server so far listens only on loopback; the sidecar is the only remote path in.
Start it in listen mode and pair your phone by exchanging public keys, following the
transport runbook in [`bootstrap.md`](bootstrap.md):

- build the daemon: `cd sidecar && cargo build --release`,
- start it in listen mode bridging to the orchestrator at `127.0.0.1:8000`,
- add the phone's public key to the trust store, and pin the Mac's public key in the
  app during first-run setup.

The phone then dials the Mac by public key over the direct, end-to-end-encrypted
link (with a relay fallback), and every turn from the app rides that tunnel to the
orchestrator you just verified.

## 7. Where to go next

- [`bootstrap.md`](bootstrap.md): the full iroh link runbook and connectivity smoke
  test.
- [`networking.md`](networking.md): running Sotto alongside a commercial VPN.
- [`specs/`](specs/): the implementation contracts (API, transport, config, data,
  tools, memory) that are the source of truth when the prose and the code disagree.
- [`../deploy/README.md`](../deploy/README.md): the deploy variants at a glance.

## License

Sotto is licensed under the GNU AGPL-3.0 ([`../LICENSE`](../LICENSE)). Running a
modified version as a network service obligates you to offer your source to its
users.
