# syntax=docker/dockerfile:1

# SOTTO TTS image: Kokoro-FastAPI.
#
# Kokoro is an 82M-parameter voice model served through Kokoro-FastAPI, which
# exposes a streaming, OpenAI-compatible /v1/audio/speech so playback starts on
# the first sentence. This image is a thin SOTTO layer over the upstream server;
# the voice is not baked here, it is chosen per request by the orchestrator from
# SOTTO_TTS_VOICE (config-and-secrets.md section 4.4), so the same image serves
# any voice.
#
# The base defaults to the CPU build, which runs anywhere (the Mac path uses it,
# and on the Mac speech is native anyway). The Linux + NVIDIA stack can build the
# GPU variant by overriding KOKORO_BASE with the CUDA image tag.
ARG KOKORO_BASE=ghcr.io/remsky/kokoro-fastapi-cpu:v0.2.4
FROM ${KOKORO_BASE}

# The orchestrator dials this port (SOTTO_TTS_HOST default :8880, matching both
# compose files). Declared here so the mapping is self-documenting.
EXPOSE 8880

LABEL org.opencontainers.image.title="sotto-tts" \
      org.opencontainers.image.description="SOTTO Kokoro-FastAPI text-to-speech service" \
      org.opencontainers.image.licenses="AGPL-3.0-or-later"
