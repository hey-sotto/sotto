# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""The shared audio wire contract: one source of truth for both sides.

This module is the machine-readable form of docs/specs/audio.md. The orchestrator
HTTP layer (``orchestrator.audio``), the STT and TTS client boundaries, and the
Kotlin/Swift client side all pin to the same constants, so a value defined once
here (a sample rate, the contract version, an SSE event name) cannot drift between
the phone and the Mac. The spec prose stays the human-readable design; this module
is the values that must be identical on both sides of the tunnel.

It is deliberately framework-free: standard-library only, no FastAPI, no backend,
no I/O. It can be imported by anything (the endpoints, the tests, a code
generator) without pulling in the web stack.

The app cannot import Python, so :func:`contract_document` renders the same
constants as a JSON-native dictionary. That rendering is checked in at
docs/specs/audio-contract.json and locked to this module by a test, giving the
client side a language-neutral copy that provably matches the server.
"""

from __future__ import annotations

from dataclasses import dataclass
from types import MappingProxyType
from typing import Final

# The audio wire contract version (audio.md preamble). A peer that receives a
# version it does not implement fails closed with 426 rather than guessing.
CONTRACT_VERSION: Final = "1"

# Headers the sidecar and the audio surface exchange (audio.md sections 2.1, 5).
CONTRACT_HEADER: Final = "X-Sotto-Contract"
PEER_HEADER: Final = "X-Sotto-Peer"
TRANSPORT_HEADER: Final = "X-Sotto-Transport"

# Sidecar placement (audio.md section 2.1). The sidecar is the only remote address
# app and orchestrator code dial; it forwards accepted iroh peers to the
# orchestrator. Both sidecars negotiate the tunnel ALPN and nothing else.
SIDECAR_SOCKET: Final = "127.0.0.1:8787"
ORCHESTRATOR_SOCKET: Final = "127.0.0.1:8000"
TUNNEL_ALPN: Final = "sotto/http/1"
TRANSPORT_DIRECT: Final = "iroh-direct"
TRANSPORT_RELAY: Final = "iroh-relay"


@dataclass(frozen=True, slots=True)
class OpusFormat:
    """A fixed Opus/Ogg wire format for one direction (audio.md section 3).

    The two directions share a codec, container, channel count, and frame size on
    purpose (one encoder and one decoder to test per platform); they differ only
    in sample rate, bitrate, and Opus application mode.

    Arguments:
        codec: The audio codec. Always ``opus`` (audio.md forbids PCM/AAC/MP3 on
            the wire).
        container: The container format. Always ``ogg``, self-describing via its
            ``OpusHead`` page.
        media_type: The full HTTP content type for this format.
        sample_rate: The encoder input rate in Hz.
        channels: Channel count. Always 1 (mono); stereo is forbidden.
        frame_ms: Opus frame duration in milliseconds.
        bitrate_bps: Target bitrate in bits per second (VBR).
        application: The Opus application mode, ``voip`` or ``audio``.
        vbr: Whether variable bitrate is used. Always True.
        dtx: Whether discontinuous transmission is used (uplink only).
        fec: Whether in-band forward error correction is used (uplink only).
    """

    codec: str
    container: str
    media_type: str
    sample_rate: int
    channels: int
    frame_ms: int
    bitrate_bps: int
    application: str
    vbr: bool
    dtx: bool
    fec: bool


# Uplink, phone microphone to Mac (audio.md section 3.1). 16 kHz matches the ASR
# input rate; DTX and FEC harden the relay path.
UPLINK: Final = OpusFormat(
    codec="opus",
    container="ogg",
    media_type="audio/ogg; codecs=opus",
    sample_rate=16000,
    channels=1,
    frame_ms=20,
    bitrate_bps=24000,
    application="voip",
    vbr=True,
    dtx=True,
    fec=True,
)

# Downlink, Mac TTS to phone speaker (audio.md section 3.2). 24 kHz is Kokoro's
# native render rate; the audio application mode favors timbre. DTX/FEC do not
# apply to the synthesized single-voice stream.
DOWNLINK: Final = OpusFormat(
    codec="opus",
    container="ogg",
    media_type="audio/ogg; codecs=opus",
    sample_rate=24000,
    channels=1,
    frame_ms=20,
    bitrate_bps=32000,
    application="audio",
    vbr=True,
    dtx=False,
    fec=False,
)

# STT response formats (audio.md section 5.1). The voice loop uses verbose_json.
STT_RESPONSE_FORMATS: Final = frozenset({"json", "verbose_json", "text"})

# Downlink audio media type per TTS response_format (audio.md sections 3.3, 6.2).
# ``opus`` is Ogg/Opus; ``pcm`` is headerless signed-16-bit-LE mono at the
# requested sample rate. A read-only mapping so callers cannot mutate the shared
# source of truth.
TTS_MEDIA_TYPES: Final[MappingProxyType[str, str]] = MappingProxyType(
    {
        "opus": "audio/ogg; codecs=opus",
        "pcm": "audio/pcm",
        "wav": "audio/wav",
        "flac": "audio/flac",
    }
)
TTS_RESPONSE_FORMATS: Final = frozenset(TTS_MEDIA_TYPES)

# Endpointing and VAD, owned by the client (audio.md section 4). The Mac never
# decides when the user stopped talking; these bound what it accepts.
PRE_ROLL_MS: Final = 300
TRAILING_SILENCE_DEFAULT_MS: Final = 600
TRAILING_SILENCE_RANGE_MS: Final = (300, 1200)
MAX_UTTERANCE_S: Final = 30
MIN_SPEECH_MS: Final = 200
MIN_DECODABLE_MS: Final = 100

# The fused voice turn (audio.md section 7). The two concurrent requests are
# correlated by a client-minted turn id; a drive POST whose audio GET has not
# arrived within this window is aborted with 409.
TURN_CORRELATION_TIMEOUT_S: Final = 2

# The audio and voice-turn endpoint paths (audio.md sections 2, 7). ``{turn_id}``
# is filled by the client-minted UUIDv4.
ENDPOINTS: Final[MappingProxyType[str, str]] = MappingProxyType(
    {
        "transcriptions": "/v1/audio/transcriptions",
        "speech": "/v1/audio/speech",
        "chat": "/v1/chat/completions",
        "voice_turn": "/v1/voice/turn",
        "voice_turn_audio": "/v1/voice/turn/{turn_id}/audio",
    }
)

# The SSE events on the voice-turn drive response (audio.md section 7.2).
SSE_EVENTS: Final = frozenset(
    {"transcript", "text.delta", "tool.call", "audio.mark", "error", "done"}
)
# The fixed order within a turn: one transcript, then text.delta/tool.call
# interleaved, then audio.mark, then one done. ``error`` may replace the tail at
# any point, so it is not part of the happy-path ordering.
SSE_EVENT_ORDER: Final = ("transcript", "text.delta", "tool.call", "audio.mark", "done")
# The SSE sentinel that terminates the stream after ``done``.
SSE_DONE_SENTINEL: Final = "[DONE]"

# The error codes the audio surface returns (audio.md sections 5.2, 6.2, 7.2).
# The registry is the shared vocabulary; the endpoints map each to its HTTP status.
ERROR_CODES: Final = frozenset(
    {
        "contract_version_mismatch",
        "unsupported_uplink_format",
        "audio_undecodable",
        "invalid_response_format",
        "invalid_temperature",
        "invalid_input",
        "stt_model_unavailable",
        "tts_model_unavailable",
        "synthesis_failed",
        "stt_failed",
        "turn_correlation_timeout",
    }
)

# The HTTP status each error code is returned with (audio.md sections 5.2, 6.2, 7
# and the section 9 conformance checklist). These statuses are binding on both
# sides, so the app pins to this mapping rather than hardcoding statuses that
# could drift from the server. ``stt_failed`` is omitted because it is carried in
# the SSE ``error`` event payload (section 7.2), not an HTTP response status.
ERROR_STATUS: Final[MappingProxyType[str, int]] = MappingProxyType(
    {
        "contract_version_mismatch": 426,
        "unsupported_uplink_format": 415,
        "audio_undecodable": 422,
        "invalid_response_format": 422,
        "invalid_temperature": 422,
        "invalid_input": 422,
        "synthesis_failed": 422,
        "stt_model_unavailable": 503,
        "tts_model_unavailable": 503,
        "turn_correlation_timeout": 409,
    }
)

# Backoff hint for a transiently unavailable recognizer or synthesizer, seconds
# (audio.md sections 5.2, 6.2). Rides the 503 as Retry-After.
RETRY_AFTER_SECONDS: Final = 2


def _format_document(fmt: OpusFormat) -> dict[str, object]:
    """Render one direction's format as a JSON-native dictionary."""
    return {
        "codec": fmt.codec,
        "container": fmt.container,
        "media_type": fmt.media_type,
        "sample_rate": fmt.sample_rate,
        "channels": fmt.channels,
        "frame_ms": fmt.frame_ms,
        "bitrate_bps": fmt.bitrate_bps,
        "application": fmt.application,
        "vbr": fmt.vbr,
        "dtx": fmt.dtx,
        "fec": fmt.fec,
    }


def contract_document() -> dict[str, object]:
    """Render the whole contract as a JSON-native dictionary.

    The result contains only JSON primitives (str, int, bool, list, dict) so it
    survives ``json.dumps``/``json.loads`` unchanged. Sets are emitted as sorted
    lists and the millisecond range as a two-element list. This is the app-facing
    copy of the contract; it is checked in at docs/specs/audio-contract.json and a
    test asserts the file equals this rendering, so the two never drift.

    Returns:
        The contract as a plain, ordered, JSON-serializable dictionary.
    """
    return {
        "version": CONTRACT_VERSION,
        "headers": {
            "contract": CONTRACT_HEADER,
            "peer": PEER_HEADER,
            "transport": TRANSPORT_HEADER,
        },
        "sidecar": {
            "socket": SIDECAR_SOCKET,
            "orchestrator_socket": ORCHESTRATOR_SOCKET,
            "alpn": TUNNEL_ALPN,
            "transport_direct": TRANSPORT_DIRECT,
            "transport_relay": TRANSPORT_RELAY,
        },
        "uplink": _format_document(UPLINK),
        "downlink": _format_document(DOWNLINK),
        "stt_response_formats": sorted(STT_RESPONSE_FORMATS),
        "tts_media_types": dict(TTS_MEDIA_TYPES),
        "endpointing": {
            "pre_roll_ms": PRE_ROLL_MS,
            "trailing_silence_default_ms": TRAILING_SILENCE_DEFAULT_MS,
            "trailing_silence_range_ms": list(TRAILING_SILENCE_RANGE_MS),
            "max_utterance_s": MAX_UTTERANCE_S,
            "min_speech_ms": MIN_SPEECH_MS,
            "min_decodable_ms": MIN_DECODABLE_MS,
        },
        "voice_turn": {
            "correlation_timeout_s": TURN_CORRELATION_TIMEOUT_S,
            "sse_events": sorted(SSE_EVENTS),
            "sse_event_order": list(SSE_EVENT_ORDER),
            "sse_done_sentinel": SSE_DONE_SENTINEL,
        },
        "endpoints": dict(ENDPOINTS),
        "error_codes": sorted(ERROR_CODES),
        "error_status": dict(ERROR_STATUS),
        "retry_after_seconds": RETRY_AFTER_SECONDS,
    }
