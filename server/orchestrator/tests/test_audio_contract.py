# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Tests for the shared audio contract (audio.md, issue #38).

``orchestrator.audio_contract`` is the single machine-readable source of truth for
the audio wire format that both the orchestrator and the app pin to. These assert
that its constants match the normative values in docs/specs/audio.md, that the
checked-in language-neutral JSON artifact never drifts from the module, and that
the HTTP layer (``orchestrator.audio``) consumes the module rather than
re-declaring the same literals.
"""

from __future__ import annotations

import json
from pathlib import Path

from orchestrator import audio_contract as ac

_REPO_ROOT = Path(__file__).resolve().parents[3]
_ARTIFACT = _REPO_ROOT / "docs" / "specs" / "audio-contract.json"


def test_contract_version_and_headers() -> None:
    # audio.md preamble and section 2.1.
    assert ac.CONTRACT_VERSION == "1"
    assert ac.CONTRACT_HEADER == "X-Sotto-Contract"
    assert ac.PEER_HEADER == "X-Sotto-Peer"
    assert ac.TRANSPORT_HEADER == "X-Sotto-Transport"


def test_sidecar_placement() -> None:
    # audio.md section 2.1: the sidecar local socket and the tunnel ALPN.
    assert ac.SIDECAR_SOCKET == "127.0.0.1:8787"
    assert ac.ORCHESTRATOR_SOCKET == "127.0.0.1:8000"
    assert ac.TUNNEL_ALPN == "sotto/http/1"
    assert ac.TRANSPORT_DIRECT == "iroh-direct"
    assert ac.TRANSPORT_RELAY == "iroh-relay"


def test_uplink_format() -> None:
    # audio.md section 3.1: Opus/Ogg, mono, 16 kHz, 20 ms, VBR with DTX and FEC.
    up = ac.UPLINK
    assert up.codec == "opus"
    assert up.container == "ogg"
    assert up.media_type == "audio/ogg; codecs=opus"
    assert up.sample_rate == 16000
    assert up.channels == 1
    assert up.frame_ms == 20
    assert up.bitrate_bps == 24000
    assert up.application == "voip"
    assert up.vbr is True
    assert up.dtx is True
    assert up.fec is True


def test_downlink_format() -> None:
    # audio.md section 3.2: Opus/Ogg, mono, 24 kHz, 20 ms, 32 kbps VBR.
    down = ac.DOWNLINK
    assert down.codec == "opus"
    assert down.container == "ogg"
    assert down.media_type == "audio/ogg; codecs=opus"
    assert down.sample_rate == 24000
    assert down.channels == 1
    assert down.frame_ms == 20
    assert down.bitrate_bps == 32000
    assert down.application == "audio"
    assert down.vbr is True


def test_response_formats() -> None:
    # audio.md sections 5.1 and 6.1.
    assert {"json", "verbose_json", "text"} == ac.STT_RESPONSE_FORMATS
    assert set(ac.TTS_MEDIA_TYPES) == {"opus", "pcm", "wav", "flac"}
    assert ac.TTS_MEDIA_TYPES["opus"] == "audio/ogg; codecs=opus"
    assert ac.TTS_MEDIA_TYPES["pcm"] == "audio/pcm"
    assert ac.TTS_MEDIA_TYPES["wav"] == "audio/wav"
    assert ac.TTS_MEDIA_TYPES["flac"] == "audio/flac"
    assert set(ac.TTS_MEDIA_TYPES) == ac.TTS_RESPONSE_FORMATS


def test_endpointing_and_vad_bounds() -> None:
    # audio.md section 4.
    assert ac.PRE_ROLL_MS == 300
    assert ac.TRAILING_SILENCE_DEFAULT_MS == 600
    assert ac.TRAILING_SILENCE_RANGE_MS == (300, 1200)
    assert ac.MAX_UTTERANCE_S == 30
    assert ac.MIN_SPEECH_MS == 200
    assert ac.MIN_DECODABLE_MS == 100


def test_voice_turn_contract() -> None:
    # audio.md section 7.
    assert ac.TURN_CORRELATION_TIMEOUT_S == 2
    assert ac.ENDPOINTS["transcriptions"] == "/v1/audio/transcriptions"
    assert ac.ENDPOINTS["speech"] == "/v1/audio/speech"
    assert ac.ENDPOINTS["chat"] == "/v1/chat/completions"
    assert ac.ENDPOINTS["voice_turn"] == "/v1/voice/turn"
    assert ac.ENDPOINTS["voice_turn_audio"] == "/v1/voice/turn/{turn_id}/audio"


def test_sse_events_and_order() -> None:
    # audio.md section 7.2: the fixed event order within a turn.
    assert {
        "transcript",
        "text.delta",
        "tool.call",
        "audio.mark",
        "error",
        "done",
    } == ac.SSE_EVENTS
    assert ac.SSE_EVENT_ORDER == (
        "transcript",
        "text.delta",
        "tool.call",
        "audio.mark",
        "done",
    )
    assert ac.SSE_DONE_SENTINEL == "[DONE]"


def test_error_codes_registry_covers_the_spec() -> None:
    # The codes the audio surface returns (audio.md sections 5.2, 6.2, 7.2).
    for code in (
        "contract_version_mismatch",
        "unsupported_uplink_format",
        "audio_undecodable",
        "invalid_response_format",
        "stt_model_unavailable",
        "tts_model_unavailable",
    ):
        assert code in ac.ERROR_CODES
    assert ac.RETRY_AFTER_SECONDS == 2


def test_error_status_mapping_matches_the_spec() -> None:
    # The HTTP statuses the audio surface returns are binding on both sides
    # (audio.md sections 5.2, 6.2, 7, and the section 9 conformance checklist), so
    # the app can pin to them instead of hardcoding them independently.
    assert ac.ERROR_STATUS["contract_version_mismatch"] == 426
    assert ac.ERROR_STATUS["unsupported_uplink_format"] == 415
    assert ac.ERROR_STATUS["audio_undecodable"] == 422
    assert ac.ERROR_STATUS["invalid_response_format"] == 422
    assert ac.ERROR_STATUS["invalid_temperature"] == 422
    assert ac.ERROR_STATUS["invalid_input"] == 422
    assert ac.ERROR_STATUS["synthesis_failed"] == 422
    assert ac.ERROR_STATUS["stt_model_unavailable"] == 503
    assert ac.ERROR_STATUS["tts_model_unavailable"] == 503
    assert ac.ERROR_STATUS["turn_correlation_timeout"] == 409
    # Every mapped code is a known code; stt_failed is SSE-only (no HTTP status).
    assert set(ac.ERROR_STATUS) <= ac.ERROR_CODES
    assert "stt_failed" not in ac.ERROR_STATUS


def test_document_is_json_native() -> None:
    # contract_document() must survive a JSON round trip unchanged so the artifact
    # can be the app's source of truth (no tuples, sets, or dataclasses leak out).
    doc = ac.contract_document()
    assert json.loads(json.dumps(doc)) == doc
    assert doc["version"] == "1"


def test_artifact_matches_module() -> None:
    # The checked-in JSON artifact is the app-facing copy of the contract; it must
    # never drift from the Python source of truth. Regenerate it if this fails.
    assert _ARTIFACT.exists(), "docs/specs/audio-contract.json is missing"
    on_disk = json.loads(_ARTIFACT.read_text())
    assert on_disk == ac.contract_document()


def test_audio_endpoint_consumes_the_contract() -> None:
    # The HTTP layer must reference the shared module, not re-declare the literals.
    from orchestrator import audio

    assert audio.CONTRACT_VERSION is ac.CONTRACT_VERSION
    assert audio._CONTRACT_HEADER is ac.CONTRACT_HEADER
    assert audio._VALID_RESPONSE_FORMATS is ac.STT_RESPONSE_FORMATS
    assert audio._TTS_MEDIA_TYPES is ac.TTS_MEDIA_TYPES
    assert audio._RETRY_AFTER_SECONDS == ac.RETRY_AFTER_SECONDS
