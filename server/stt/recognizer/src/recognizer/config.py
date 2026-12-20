# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors

"""Service settings, read once from the environment (documented in server/stt/CLAUDE.md)."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

# Documented default model tag, echoed in the response ``model`` field.
DEFAULT_MODEL_TAG = "parakeet-tdt-0.6b-v2"
# The service binds loopback only. This is deliberately not configurable.
BIND_HOST = "127.0.0.1"


@dataclass(frozen=True, slots=True)
class Settings:
    """Tunables of the recognizer service. Every field has the documented default."""

    model_dir: Path | None = None
    model_tag: str = DEFAULT_MODEL_TAG
    port: int = 8001
    threads: int = 4
    queue_depth: int = 2
    speculative_gap_ms: int = 300
    max_audio_s: float = 30.0
    min_audio_ms: int = 100
    # An Opus packet this small or smaller is a DTX update, never speech.
    dtx_update_bytes: int = 2
    # int16 RMS below which a decoded packet or block is not speech.
    rms_floor: float = 150.0
    retry_after_s: int = 1
    load_retry_after_s: int = 5

    @classmethod
    def from_env(cls, env: dict[str, str] | None = None) -> Settings:
        """Build settings from ``SOTTO_RECOGNIZER_*`` variables, defaults when unset."""
        e = os.environ if env is None else env
        d = cls()

        def num[T: (int, float)](name: str, default: T) -> T:
            raw = e.get(f"SOTTO_RECOGNIZER_{name}")
            return type(default)(raw) if raw else default

        model_dir = e.get("SOTTO_RECOGNIZER_MODEL_DIR")
        return cls(
            model_dir=Path(model_dir) if model_dir else None,
            model_tag=e.get("SOTTO_RECOGNIZER_MODEL_TAG") or d.model_tag,
            port=num("PORT", d.port),
            threads=num("THREADS", d.threads),
            queue_depth=num("QUEUE_DEPTH", d.queue_depth),
            speculative_gap_ms=num("GAP_MS", d.speculative_gap_ms),
            max_audio_s=num("MAX_AUDIO_S", d.max_audio_s),
            min_audio_ms=num("MIN_AUDIO_MS", d.min_audio_ms),
            dtx_update_bytes=num("DTX_UPDATE_BYTES", d.dtx_update_bytes),
            rms_floor=num("RMS_FLOOR", d.rms_floor),
        )
