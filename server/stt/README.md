# STT service

Speech to text. On the Mac, **Parakeet V3** runs natively on the Neural Engine (via
FluidAudio or a parakeet-mlx server) for roughly 80ms-class latency, so it is
supervised by the [`mac-app/`](../../mac-app/), not containerized.

This directory holds the **whisper.cpp** server, the multilingual fallback and the
path used in the Linux + NVIDIA container deployment. It exposes a transcription
endpoint the orchestrator calls.

## How the orchestrator reaches it

The orchestrator does not load a recognizer in-process. It calls an
OpenAI-compatible transcription server through the `SttClient` boundary
(`server/orchestrator/src/orchestrator/stt/`) and exposes
`POST /v1/audio/transcriptions` per [`docs/specs/audio.md`](../../docs/specs/audio.md)
section 5. The primary recognizer is pointed at by two environment variables (both
have loopback native defaults, so a Mac install that runs Parakeet locally needs no
config):

- `SOTTO_STT_URL`: base URL of the recognizer (default `http://127.0.0.1:8001`). The
  container path overrides this to reach the whisper.cpp service in this directory.
- `SOTTO_STT_MODEL`: the STT model tag (default `parakeet-v3`). Placeholder-safe: the
  recognizer maps an unknown tag to its loaded model and echoes the resolved name, so
  swapping the verified Parakeet V3 tag is a config change, not a code edit.

The recognizer must expose the OpenAI transcription shape: a multipart
`POST /v1/audio/transcriptions` (`file`, `model`, `language`, `response_format`,
optional `prompt`, `temperature`) returning `verbose_json`, plus a `GET /health`
readiness probe. parakeet-mlx and the whisper.cpp server both speak this, so both
backends (`stt/backends/parakeet.py`, `stt/backends/whisper.py`) share one client.

## The whisper.cpp fallback and switchover

whisper.cpp is the multilingual standby: on the Mac it sits behind Parakeet, and in
the Linux + NVIDIA container it is the sole recognizer. The switchover
(`stt/fallback.py`, `FallbackSttClient`) is opt-in and reactive:

- `SOTTO_STT_FALLBACK_URL`: base URL of the whisper.cpp standby. Unset (the default)
  leaves a single primary in the path; setting it arms the switchover.
- `SOTTO_STT_FALLBACK_MODEL`: the fallback model tag (default
  `whisper-large-v3-turbo`). Placeholder-safe, like `SOTTO_STT_MODEL`.

Each turn tries the primary first. Only when it is *unavailable* (a cold or crashed
recognizer, an `SttUnavailableError`) does the turn fail over to whisper.cpp, so a
recovered primary is picked up on the next turn with no health poll. A recognizer
that decodes the utterance and rejects it as undecodable or too short
(`SttBadAudioError`) is terminal and is not retried on the fallback, because the same
bytes fail there too. When both legs are down the endpoint returns `503` with a
`Retry-After` per [`docs/specs/audio.md`](../../docs/specs/audio.md) section 5.2.

Running the Parakeet or whisper.cpp server (the model download and native serving) is
a hardware-backed, self-hosted step outside the cloud test gate; the switchover logic
itself is covered by `test:ci` through a mocked transport.

The `Dockerfile` builds the whisper.cpp HTTP server from source at a pinned tag, so
the image is multi-arch (the upstream published image is amd64 only). The transcription
model is never baked in: mount a ggml weights file at `WHISPER_MODEL` (the path is
injected via config, not committed content), and the container fails loudly if it is
absent.

Upstream:

- Parakeet V3 / FluidAudio: https://github.com/FluidInference/FluidAudio
- parakeet-mlx: https://github.com/senstella/parakeet-mlx
- whisper.cpp: https://github.com/ggml-org/whisper.cpp
