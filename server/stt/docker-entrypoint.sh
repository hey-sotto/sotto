#!/usr/bin/env sh
# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

# SOTTO STT container entrypoint (whisper.cpp server).
#
# The model is injected via config, never baked into the image: WHISPER_MODEL
# names a ggml weights file that must be mounted at runtime (config-and-secrets.md
# section 4.4). Fail loudly with a clear message if it is absent, rather than
# letting whisper-server emit an opaque load error. Bind all interfaces so the
# published port reaches the service; the port matches SOTTO_STT_HOST.
set -e

if [ ! -f "${WHISPER_MODEL}" ]; then
    echo "STT model not found at WHISPER_MODEL=${WHISPER_MODEL}." >&2
    echo "Mount a whisper ggml model file there (the weights are injected via config, not baked into the image)." >&2
    exit 1
fi

exec whisper-server \
    --host 0.0.0.0 \
    --port "${SOTTO_STT_PORT}" \
    --model "${WHISPER_MODEL}" \
    "$@"
