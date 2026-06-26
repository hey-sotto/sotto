# STT service

Speech to text. On the Mac, **Parakeet V3** runs natively on the Neural Engine (via
FluidAudio or a parakeet-mlx server) for roughly 80ms-class latency, so it is
supervised by the [`mac-app/`](../../mac-app/), not containerized.

This directory holds the **whisper.cpp** server, the multilingual fallback and the
path used in the Linux + NVIDIA container deployment. It exposes a transcription
endpoint the orchestrator calls.

This is a placeholder until the service Dockerfile and config land (roadmap Phase 3).

Upstream:

- Parakeet V3 / FluidAudio: https://github.com/FluidInference/FluidAudio
- parakeet-mlx: https://github.com/senstella/parakeet-mlx
- whisper.cpp: https://github.com/ggml-org/whisper.cpp
