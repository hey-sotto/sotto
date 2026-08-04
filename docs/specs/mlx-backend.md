# Sotto scope: a real MLX LLM backend

> Status: **proposal / scope**, not a ratified contract and not yet implemented. It records what "serve the LLM tier on MLX" actually requires, what already works, and the concrete work to close the gap, so the decision to build it (or not) is made with eyes open. When it graduates to built, the relevant parts fold into `config-and-secrets.md` and `agent-loop.md` and this file is retired.

## 1. Why this exists

The design (docs/index.html, "Ollama then MLX on the hot path") and CLAUDE.md describe the mini serving the Gemma 4 tiers as **MLX variants** (`...-mlx`) for Apple Silicon acceleration. In practice the running mini serves the plain GGUF tags through Ollama (`gemma4:26b`, `gemma4:31b-it-qat`), and the `-mlx` tags do not load: selecting `gemma4:26b-mlx` as the active model leaves it "Active but Not loaded" while `gemma4:26b` is the one resident. So today Sotto is **not** using MLX, and naming a tag `-mlx` does not make it so.

This document scopes making MLX real.

## 2. The core fact: Ollama is not MLX

Ollama runs **GGUF** models through llama.cpp with a Metal backend. It has no MLX runtime. A model named `*-mlx` inside Ollama is therefore either a mislabelled GGUF or an MLX-format import Ollama cannot execute; the latter is what the mini is hitting (the tag exists on disk but never becomes resident). "MLX acceleration" is a different runtime: Apple's `mlx` / `mlx-lm`, which ships `mlx_lm.server`, an **OpenAI-compatible** HTTP server (`/v1/chat/completions`, `/v1/models`).

There is no MLX-vs-GGUF switch inside Ollama to flip. Real MLX means running a second engine (`mlx_lm.server`) and pointing Sotto's completion traffic at it.

## 3. What already works (the easy half)

The orchestrator's LLM backend (`model/backends/ollama.py`, wired from `OLLAMA_HOST`) talks to the model engine over two API families:

- **Completions**: `POST /v1/chat/completions` (OpenAI-compatible, SSE). `mlx_lm.server` implements exactly this. Pointing `OLLAMA_HOST` at an `mlx_lm.server` instance makes turns run on MLX with **no orchestrator code change** to the hot path. `config-and-secrets.md` already notes `base_url` may be any Ollama-/OpenAI-compatible host.
- **Health**: `GET /v1/models`. `mlx_lm.server` serves this too, so `/health/ready` stays honest.

So the latency-critical path (a chat or voice turn) is already portable to MLX by configuration alone.

## 4. What does not work (the gap)

The **model-management** surface (`models_rest.py`, issue #226) uses Ollama-**native** endpoints that `mlx_lm.server` does not have:

| Sotto need | Ollama native | MLX equivalent |
|---|---|---|
| list installed (`GET /v1/models` Sotto shape) | `/api/tags` | none (a served model list only) |
| resident set / residency (`ollama ps`) | `/api/ps` | n/a (see below) |
| pin resident (`keep_alive: -1`) | `/api/generate` | **unnecessary** |
| pull a tag | `/api/pull` | none (models are fetched out of band, e.g. `huggingface-cli`) |

The key simplification: **`mlx_lm.server` loads one model at startup and holds it resident for its lifetime.** There is no idle unload, so the entire pin / keep-alive / cold-start problem this epic is about **does not exist** under MLX. The Models pane's pin controls are moot; its pull/list controls have no backend.

## 5. Options

**Option A: MLX for completions, Ollama retained for management + embeddings (recommended).**
Run `mlx_lm.server` for the chat model on one port and keep Ollama for the embedding model (`bge-m3`, used by memory recall) and as the model-management/pull surface. Point the orchestrator's completion `base_url` at MLX and leave the management client on Ollama. Cost: two engines resident; the management pane would list Ollama's models, not the MLX one, so the "active model" concept needs to either hide under MLX or gain an MLX-aware branch.

**Option B: MLX only, drop the management surface.**
`mlx_lm.server` is the sole LLM engine; the Models pane's pin/pull/list is disabled or hidden when the backend is MLX (there is one model, always warm). Embeddings still need a provider (Ollama or an MLX embedding server). Simplest hot path, but loses in-app model management and needs the embedding question answered.

## 6. Work items (if built)

1. **Config**: a backend-kind switch (e.g. `SOTTO_LLM_BACKEND=ollama|mlx` or simply a distinct completion `base_url`), and a way to name the single MLX model for the router's tier aliases.
2. **Management client**: make `ModelManagementClient` optional / backend-aware so `models_rest` degrades gracefully when the backend is MLX (report the one served model, no pin, no pull), instead of 502-ing on absent `/api/*`. The residency check added in this same change (`_is_resident`) already fails a pin honestly; under MLX the pane should not offer pinning at all.
3. **Supervisor (mac-app + `deploy/mac-mini`)**: a launchd agent / `ManagedService` for `mlx_lm.server` (install, port, model path, readiness on `GET /v1/models`), and the deps check knows about it.
4. **Docs**: fold the settled parts into `config-and-secrets.md` (the new variables) and `agent-loop.md` (backend note), correct CLAUDE.md's "the deploy config overrides with the real `-mlx` tags" line, and pin the real MLX model source.
5. **Verify on hardware** (`test:hardware`): first-token latency and tokens/sec MLX vs GGUF on the 48 GB mini, and that MLX + embeddings + speech still fit the memory budget.

## 7. Recommendation

Until the above lands, **use the GGUF tags** (`gemma4:26b`, `gemma4:31b-it-qat`) as the active model: they load, they pin, and with `OLLAMA_KEEP_ALIVE=-1` (see `deploy/mac-mini`) they stay warm. Do not set a `-mlx` tag active under Ollama; it will not serve. MLX is a worthwhile latency win but it is a deployment project (a second engine), not a tag rename.
