# TTS service

Text to speech. **Kokoro** is an 82M-parameter model that sounds close to far larger
systems and runs faster than real time. It is served through **Kokoro-FastAPI**,
which exposes a streaming, OpenAI-compatible `/v1/audio/speech` endpoint so playback
starts on the first sentence.

This directory holds the Kokoro-FastAPI service definition. The `Dockerfile` is a
thin sotto layer over the upstream Kokoro-FastAPI image (CPU by default; override
the `KOKORO_BASE` build arg for the CUDA variant). The voice is not baked into the
image: the orchestrator selects it per request from `SOTTO_TTS_VOICE`.

Upstream:

- Kokoro: https://github.com/hexgrad/kokoro
- Kokoro-FastAPI: https://github.com/remsky/Kokoro-FastAPI
