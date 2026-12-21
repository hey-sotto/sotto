# STT service

Speech to text. On the Mac, the recognizer is **Parakeet TDT 0.6B v2** (English),
served by a small supervised loopback service built on sherpa-onnx (int8 model, 4 decode
threads, listening on `127.0.0.1:8001`). It is installed and supervised by the
[`mac-app/`](../../mac-app/) as a launchd agent, opt-in, and is not containerized. The
service is planned work (hey-sotto/sotto#103); its design is
[`docs/superpowers/specs/2026-12-15-mac-stt-design.md`](../../docs/superpowers/specs/2026-12-15-mac-stt-design.md)
and the phone-driven dictation path it serves is
[`docs/specs/audio.md`](../../docs/specs/audio.md) section 12. It holds audio in
memory only and writes no audio or transcript text to disk or logs.

This directory holds the **whisper.cpp** server, which stays as the multilingual fallback
and as the path used in the Linux + NVIDIA container deployment. It exposes a
transcription endpoint the orchestrator calls.

## Licenses and attribution

- The model, NVIDIA Parakeet TDT 0.6B v2 (via the sherpa-onnx export), is licensed
  CC-BY-4.0. Attribution is required: it must appear in the Mac app's licenses screen and
  in the docs, and any redistribution must keep it.
- The sherpa-onnx library is Apache-2.0.
- The model is downloaded when the owner enables the setting, from the upstream release
  with a pinned SHA-256. It is never vendored in the app bundle.

## How the orchestrator reaches it

The orchestrator does not load a recognizer in-process. It calls an
OpenAI-compatible transcription server through the `SttClient` boundary
(`server/orchestrator/src/orchestrator/stt/`) and exposes
`POST /v1/audio/transcriptions` per [`docs/specs/audio.md`](../../docs/specs/audio.md)
section 5. The primary recognizer is pointed at by two environment variables (both
have loopback native defaults, so a Mac install that runs the Parakeet service
locally needs no config):

- `SOTTO_STT_URL`: base URL of the recognizer (default `http://127.0.0.1:8001`). The
  container path overrides this to reach the whisper.cpp service in this directory.
- `SOTTO_STT_MODEL`: the STT model tag (documented default `parakeet-tdt-0.6b-v2`; the orchestrator's built-in default moves
  from `parakeet-v3` with the orchestrator issue). Placeholder-safe: the
  recognizer maps an unknown tag to its loaded model and echoes the resolved name, so
  swapping the verified Parakeet tag is a config change, not a code edit.

The recognizer must expose the OpenAI transcription shape returning `verbose_json`,
plus a `GET /health` readiness probe. The whisper.cpp server takes a multipart body.
The Mac recognizer service takes the raw streamed body of `audio.md` section 5.1 mode A
and answers multipart `415`; both backends (`stt/backends/parakeet.py`,
`stt/backends/whisper.py`) share one client, which the orchestrator streaming issue
moves to the raw body for the Mac leg.

## The whisper.cpp fallback and switchover

whisper.cpp is the multilingual standby: on the Mac it sits behind the Parakeet service, and in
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

Running the Parakeet service or the whisper.cpp server (the model download and native serving) is
a hardware-backed, self-hosted step outside the cloud test gate; the switchover logic
itself is covered by `test:ci` through a mocked transport.

The `Dockerfile` builds the whisper.cpp HTTP server from source at a pinned tag, so
the image is multi-arch (the upstream published image is amd64 only). The transcription
model is never baked in: mount a ggml weights file at `WHISPER_MODEL` (the path is
injected via config, not committed content), and the container fails loudly if it is
absent.

Upstream:

- sherpa-onnx (Apache-2.0): https://github.com/k2-fsa/sherpa-onnx
- FluidAudio (Core ML Parakeet, an untested alternative): https://github.com/FluidInference/FluidAudio
- parakeet-mlx: https://github.com/senstella/parakeet-mlx
- whisper.cpp: https://github.com/ggml-org/whisper.cpp
