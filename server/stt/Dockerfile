# syntax=docker/dockerfile:1

# sotto STT image: whisper.cpp server.
#
# On the Mac, Parakeet TDT 0.6B v2 runs natively through sherpa-onnx on the CPU and
# is supervised by the mac-app, so it is not containerized. This image is the multilingual
# fallback and the STT path used in the Linux + NVIDIA deployment. It builds the
# whisper.cpp HTTP server from source at a pinned tag, so it is multi-arch (the
# upstream published image is amd64 only, which would break an Apple Silicon
# `docker compose build`).
#
# The transcription MODEL is never baked: whisper ggml weights are large and the
# tag is unverified, so the model file is provided at runtime through a mounted
# volume and its path is injected via config (WHISPER_MODEL), matching
# config-and-secrets.md section 4.4 (SOTTO_STT_MODEL). GGML_NATIVE is off so the
# build does not tune for the builder's exact CPU (which also fails under the
# cross-arch emulation CI uses for multi-arch builds).

ARG WHISPER_REF=v1.7.4

FROM debian:bookworm-slim AS build
RUN apt-get update && apt-get install -y --no-install-recommends \
        build-essential cmake git ca-certificates \
    && rm -rf /var/lib/apt/lists/*
ARG WHISPER_REF
WORKDIR /src
RUN git clone --depth 1 --branch "${WHISPER_REF}" https://github.com/ggml-org/whisper.cpp .
RUN cmake -B build \
        -DWHISPER_BUILD_SERVER=ON \
        -DGGML_NATIVE=OFF \
        -DCMAKE_BUILD_TYPE=Release \
    && cmake --build build --config Release -j --target whisper-server

FROM debian:bookworm-slim AS runtime
# Only the C++ runtime the server links against; no build toolchain in the image.
RUN apt-get update && apt-get install -y --no-install-recommends \
        libgomp1 ca-certificates \
    && rm -rf /var/lib/apt/lists/*

# The server binary plus the whisper/ggml shared libraries. ldconfig recreates
# the soname symlinks (for example libwhisper.so.1) from each library's SONAME.
COPY --from=build /src/build/bin/whisper-server /usr/local/bin/whisper-server
COPY --from=build /src/build/src/libwhisper.so.* /usr/local/lib/
COPY --from=build /src/build/ggml/src/libggml*.so /usr/local/lib/
RUN ldconfig

# Where the orchestrator dials (SOTTO_STT_HOST default :8001, matching both
# compose files) and where the model is expected. The model path is config, not
# content: mount a ggml model file here at runtime.
ENV SOTTO_STT_PORT=8001 \
    WHISPER_MODEL=/models/ggml-model.bin
EXPOSE 8001

COPY docker-entrypoint.sh /usr/local/bin/docker-entrypoint.sh

LABEL org.opencontainers.image.title="sotto-stt" \
      org.opencontainers.image.description="sotto whisper.cpp speech-to-text fallback service" \
      org.opencontainers.image.licenses="AGPL-3.0-only"

# Drop privileges: whisper-server runs as an unprivileged user, not root. The
# binary lives in a system path readable by all, the model is mounted read-only,
# and the bound port (8001) is above 1024, so no root capability is needed.
RUN useradd --system --uid 10001 --create-home --home-dir /home/sotto sotto
USER sotto

ENTRYPOINT ["docker-entrypoint.sh"]
