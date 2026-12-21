# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors

"""The OpenAI-compatible audio surface: speech-to-text and text-to-speech.

``POST /v1/audio/transcriptions`` is the composable STT primitive from
docs/specs/audio.md section 5. It accepts a complete utterance two ways, the live
streaming uplink (``audio/ogg; codecs=opus`` or ``audio/L16`` request body, the
voice-loop default) and OpenAI multipart (``file`` field, for SDKs, tests, and file
replay), hands it to the configured recognizer through the
:class:`~orchestrator.stt.types.SttClient` boundary, and shapes the reply. A raw
uplink body is streamed through to the recognizer as it arrives, never buffered or
written to disk (section 12.2); multipart is buffered.

``POST /v1/audio/speech`` is the composable TTS primitive from audio.md section 6.
It takes plain text and a selectable voice, and streams the synthesized audio
chunk by chunk (the container header first, then audio sentence by sentence)
through the :class:`~orchestrator.tts.types.TtsClient` boundary so playback starts
on the first chunk.

The HTTP layer stays thin: recognition and synthesis live behind their clients, so
this module only validates the request, parses parameters, and serializes or
proxies the result. Each client is provided via a FastAPI dependency so tests
override it with an in-process fake. Peer authentication is the iroh identity
enforced at the sidecar (see ``main.py``); these endpoints introduce no token and
never return 401/403.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator

from fastapi import APIRouter, Depends, Header, Request
from fastapi.responses import JSONResponse, PlainTextResponse, Response, StreamingResponse
from pydantic import BaseModel, Field
from starlette.requests import ClientDisconnect

from orchestrator import audio_contract
from orchestrator.config import SttConfig, load_stt_config, load_tts_config
from orchestrator.errors import APIError, error_body
from orchestrator.stt.backends.parakeet import ParakeetSttClient
from orchestrator.stt.backends.whisper import WhisperCppSttClient
from orchestrator.stt.fallback import FallbackSttClient
from orchestrator.stt.types import (
    StreamingSttClient,
    SttBadAudioError,
    SttClient,
    SttUnavailableError,
    TranscribeRequest,
    Transcript,
)
from orchestrator.tts.backends.kokoro import KokoroTtsClient
from orchestrator.tts.types import (
    SpeakRequest,
    TtsBadRequestError,
    TtsClient,
    TtsUnavailableError,
)

logger = logging.getLogger(__name__)

router = APIRouter()

# The audio wire constants come from the shared contract module so the endpoints
# and the app pin to the same values (audio.md, orchestrator.audio_contract). A
# request that names a version this service does not implement fails closed with
# 426 rather than guessing; responses echo it so a peer can confirm the version.
CONTRACT_VERSION = audio_contract.CONTRACT_VERSION
_CONTRACT_HEADER = audio_contract.CONTRACT_HEADER

# The uplink codec is Opus in an Ogg container; nothing else is accepted on the
# streaming path (audio.md section 3.3). Multipart is the SDK-compatibility mode.
_OGG_PREFIX = "audio/ogg"
_MULTIPART_PREFIX = "multipart/form-data"
# PCM16 fallback uplink (audio.md section 12.8), streamed through like Ogg Opus. Its
# rate and channel count are the recognizer's to check (415 on another value).
_L16_PREFIX = "audio/l16"

# A health probe must not stall a readiness answer.
_STT_PROBE_TIMEOUT_S = 1.0

_VALID_RESPONSE_FORMATS = audio_contract.STT_RESPONSE_FORMATS

# Backoff hint for a transiently unavailable recognizer or synthesizer (cold load
# or restart).
_RETRY_AFTER_SECONDS = audio_contract.RETRY_AFTER_SECONDS

# Downlink audio media type per TTS response_format (audio.md sections 3.2, 6.2).
# ``opus`` is Ogg/Opus; ``pcm`` is headerless signed-16-bit-LE mono at the
# requested sample rate. The set of formats is enforced by the request schema.
_TTS_MEDIA_TYPES = audio_contract.TTS_MEDIA_TYPES


def build_stt_client(config: SttConfig) -> SttClient:
    """Build the STT client for a configuration (audio.md section 5).

    The primary is always the Parakeet backend. When a whisper.cpp fallback URL is
    configured the pair is wrapped in the :class:`FallbackSttClient` switchover;
    otherwise the primary serves alone, so a plain Mac install with no standby is
    unchanged.

    Arguments:
        config: The resolved STT configuration.

    Returns:
        A single recognizer client, or the switchover composite when a fallback is
        configured. Either way an ``SttClient`` the endpoint uses uniformly.
    """
    primary = ParakeetSttClient(config.base_url, model=config.model)
    if not config.has_fallback:
        return primary
    fallback = WhisperCppSttClient(config.fallback_url, model=config.fallback_model)
    return FallbackSttClient(primary, fallback)


# Built once from config; tests override get_stt_client with a scripted fake.
_stt_config = load_stt_config()
_stt_client: SttClient = build_stt_client(_stt_config)


def get_stt_client() -> SttClient:
    """Provide the process-wide STT client.

    Returns:
        The configured recognizer client. Overridden in tests via
        ``app.dependency_overrides`` to inject a deterministic fake.
    """
    return _stt_client


# Built once from config; tests override get_tts_client with a scripted fake.
_tts_config = load_tts_config()
_tts_client: TtsClient = KokoroTtsClient(
    _tts_config.base_url, model=_tts_config.model, voice=_tts_config.voice
)


def get_tts_client() -> TtsClient:
    """Provide the process-wide TTS client.

    Returns:
        The configured Kokoro-FastAPI synthesizer client. Overridden in tests via
        ``app.dependency_overrides`` to inject a deterministic fake.
    """
    return _tts_client


def _reject(status_code: int, message: str, *, code: str, type_: str) -> APIError:
    """Build an APIError for an uplink contract violation on this endpoint."""
    return APIError(status_code=status_code, message=message, type_=type_, code=code)


def _validate_response_format(raw: str | None) -> str:
    """Return the response format, defaulting to ``json`` (audio.md section 5.1).

    Arguments:
        raw: The requested format, or None when the field is absent.

    Returns:
        The validated format.

    Raises:
        APIError: 422 when the requested format is not one of the enumerated set.
    """
    fmt = raw or "json"
    if fmt not in _VALID_RESPONSE_FORMATS:
        raise _reject(
            422,
            f"response_format '{fmt}' is not one of json, verbose_json, text",
            code="invalid_response_format",
            type_="invalid_request_error",
        )
    return fmt


def _parse_temperature(raw: str | None) -> float:
    """Parse the temperature field, defaulting to 0.0.

    Arguments:
        raw: The requested temperature as a string, or None.

    Returns:
        The parsed temperature.

    Raises:
        APIError: 422 when the value is not a number.
    """
    if raw is None or raw == "":
        return 0.0
    try:
        return float(raw)
    except ValueError as exc:
        raise _reject(
            422,
            "temperature must be a number",
            code="invalid_temperature",
            type_="invalid_request_error",
        ) from exc


async def _read_uplink(request: Request, stt_model: str) -> tuple[str, TranscribeRequest]:
    """Read the utterance and parameters from either uplink mode.

    Streaming mode reads the raw body and takes parameters from the query string;
    multipart mode reads the ``file`` part and its sibling form fields. Anything
    else is an unsupported uplink format.

    Arguments:
        request: The incoming request.
        stt_model: The server default model tag, used when none is supplied.

    Returns:
        The response format and a ready TranscribeRequest.

    Raises:
        APIError: 415 for an unsupported uplink content type, 422 for missing or
            empty audio, and the format/temperature validation errors.
    """
    content_type = request.headers.get("content-type", "")

    if content_type.startswith(_MULTIPART_PREFIX):
        form = await request.form()
        upload = form.get("file")
        if upload is None or isinstance(upload, str):
            raise _reject(
                422,
                "multipart transcription requires a 'file' part",
                code="audio_undecodable",
                type_="invalid_request_error",
            )
        audio = await upload.read()
        # Close the spooled upload promptly so its temp file is released here
        # rather than in a later deallocator (a Python 3.14 unraisable warning).
        await upload.close()
        response_format = _validate_response_format(_form_str(form.get("response_format")))
        params = TranscribeRequest(
            audio=audio,
            content_type=upload.content_type or "application/octet-stream",
            model=_form_str(form.get("model")) or stt_model,
            language=_form_str(form.get("language")) or "en",
            prompt=_form_str(form.get("prompt")) or "",
            temperature=_parse_temperature(_form_str(form.get("temperature"))),
        )
        return response_format, params

    if content_type.startswith(_OGG_PREFIX):
        audio = await request.body()
        query = request.query_params
        response_format = _validate_response_format(query.get("response_format"))
        params = TranscribeRequest(
            audio=audio,
            content_type=content_type,
            model=query.get("model") or stt_model,
            language=query.get("language") or "en",
            prompt=query.get("prompt") or "",
            temperature=_parse_temperature(query.get("temperature")),
        )
        return response_format, params

    raise _reject(
        415,
        "uplink must be audio/ogg; codecs=opus or multipart/form-data",
        code="unsupported_uplink_format",
        type_="invalid_request_error",
    )


def _form_str(value: object) -> str | None:
    """Return a form field as a string, or None when absent or a file part."""
    return value if isinstance(value, str) else None


def _serialize(transcript: Transcript, response_format: str) -> Response:
    """Render a transcript in the requested response format (audio.md section 5.2).

    Arguments:
        transcript: The recognizer result.
        response_format: One of ``json``, ``verbose_json``, ``text``.

    Returns:
        The response body: plain text for ``text``, ``{"text": ...}`` for
        ``json``, and the full verbose shape (segments, duration, diagnostics)
        for ``verbose_json``. Every response echoes the contract version.
    """
    headers = {_CONTRACT_HEADER: CONTRACT_VERSION}
    if response_format == "text":
        return PlainTextResponse(transcript.text, headers=headers)
    if response_format == "json":
        return JSONResponse({"text": transcript.text}, headers=headers)
    return JSONResponse(_verbose_body(transcript), headers=headers)


def _verbose_body(transcript: Transcript) -> dict[str, object]:
    """Build the verbose_json body (audio.md section 5.2)."""
    x_sotto: dict[str, object] = {}
    if transcript.rtf is not None:
        x_sotto["rtf"] = transcript.rtf
    if transcript.decode_ms is not None:
        x_sotto["decode_ms"] = transcript.decode_ms
    if transcript.speculative is not None:
        x_sotto["speculative"] = transcript.speculative
    if transcript.forward_ms is not None:
        x_sotto["forward_ms"] = transcript.forward_ms
    return {
        "task": "transcribe",
        "language": transcript.language,
        "duration": transcript.duration,
        "text": transcript.text,
        "segments": [
            {
                "id": seg.id,
                "seek": seg.seek,
                "start": seg.start,
                "end": seg.end,
                "text": seg.text,
                "avg_logprob": seg.avg_logprob,
                "no_speech_prob": seg.no_speech_prob,
                "compression_ratio": seg.compression_ratio,
            }
            for seg in transcript.segments
        ],
        "model": transcript.model,
        "x_sotto": x_sotto,
    }


def _bad_audio_error(exc: SttBadAudioError) -> APIError:
    """The terminal 422 for audio the recognizer rejected (audio.md section 5.2).

    Retrying the same bytes will fail again, unlike the 503 unavailable path.
    """
    logger.info("STT rejected the audio: %s", exc)
    return _reject(
        422,
        "the audio could not be transcribed (undecodable or too short)",
        code="audio_undecodable",
        type_="invalid_request_error",
    )


def _unavailable_response(exc: SttUnavailableError) -> JSONResponse:
    """The 503 with ``Retry-After`` for a cold, busy or crashed recognizer.

    Returned directly rather than via APIError so the retry hint rides the response.
    The recognizer's own hint is passed through when it sent one (a streamed request
    cannot be replayed, so the phone decides what to do with it).
    """
    logger.warning("STT backend unavailable: %s", exc)
    retry_after = exc.retry_after if exc.retry_after is not None else _RETRY_AFTER_SECONDS
    return JSONResponse(
        status_code=503,
        headers={"Retry-After": str(retry_after), _CONTRACT_HEADER: CONTRACT_VERSION},
        content=error_body(
            "the speech recognizer is not available",
            type_="upstream_error",
            param=None,
            code="stt_model_unavailable",
        ),
    )


def _is_streamed_uplink(content_type: str) -> bool:
    """Whether a request body is a raw uplink that can be streamed through."""
    lowered = content_type.lower()
    return lowered.startswith(_OGG_PREFIX) or lowered.startswith(_L16_PREFIX)


async def _body_chunks(request: Request) -> AsyncIterator[bytes]:
    """Yield the request body as it arrives, one non-empty chunk at a time.

    The consumer pulls the next chunk only after the last was forwarded, so reading
    ahead is bounded by the transport's buffers. A phone that disconnects mid-body
    raises ``ClientDisconnect`` here, which aborts the upstream request.
    """
    async for chunk in request.stream():
        if chunk:
            yield chunk


async def _stream_uplink(
    request: Request, stt: StreamingSttClient, model: str, content_type: str
) -> Response:
    """Stream a raw uplink body to the recognizer and shape the reply.

    Arguments:
        request: The incoming request; its body is forwarded unread-ahead.
        stt: A recognizer client that takes a stream.
        model: The server default model tag, used when the query names none.
        content_type: The uplink media type, forwarded unchanged.

    Returns:
        The transcript in the requested format, or the recognizer's own 503 with its
        ``Retry-After``. A streamed body is never replayed to a fallback.

    Raises:
        APIError: 422 for a bad format or audio the recognizer rejected.
    """
    query = request.query_params
    response_format = _validate_response_format(query.get("response_format"))
    try:
        transcript = await stt.transcribe_stream(
            _body_chunks(request),
            content_type=content_type,
            model=query.get("model") or model,
            language=query.get("language") or "en",
            prompt=query.get("prompt") or "",
        )
    except ClientDisconnect:
        # The phone cancelled the capture: the upstream request is already aborted,
        # and nobody is left to answer.
        return Response(status_code=499)
    except SttBadAudioError as exc:
        raise _bad_audio_error(exc) from exc
    except SttUnavailableError as exc:
        return _unavailable_response(exc)
    return _serialize(transcript, response_format)


async def stt_available(stt: SttClient) -> bool:
    """Whether the phone may stream its uplink to the Mac recognizer right now.

    True when streaming is configured and the recognizer's health probe answers 200
    (its model is loaded). The probe sends no audio and the recognizer logs no text
    for it; it is bounded so a hung recognizer cannot stall the caller.

    Arguments:
        stt: The configured recognizer client.

    Returns:
        False when streaming is off, the client cannot stream, or the probe fails.
    """
    probe = getattr(stt, "streaming_health", None)
    if probe is None or not load_stt_config().stream:
        return False
    try:
        return bool(await asyncio.wait_for(probe(), timeout=_STT_PROBE_TIMEOUT_S))
    except (TimeoutError, OSError):
        return False


@router.post("/v1/audio/transcriptions")
async def transcriptions(
    request: Request,
    stt: SttClient = Depends(get_stt_client),
    x_sotto_contract: str | None = Header(default=None),
) -> Response:
    """Transcribe a complete utterance (audio.md section 5).

    Accepts a raw streaming uplink (Ogg Opus or L16) or an OpenAI multipart body. A
    raw body is streamed to the recognizer as it arrives (audio.md section 12.2) when
    streaming is configured and the client supports it; otherwise, and for multipart,
    the body is buffered. The phone owns endpointing, so the server transcribes
    whatever arrived when the body closed and never imposes its own silence
    detection (audio.md section 4).

    Arguments:
        request: The incoming request, read directly so one endpoint serves both
            the raw-body and multipart uplink modes.
        stt: The recognizer client, injected via dependency for testability.
        x_sotto_contract: The audio wire contract version the caller implements.

    Returns:
        The transcription response in the requested format.

    Raises:
        APIError: 426 on a contract-version mismatch, 415 for an unsupported
            uplink type, 422 for empty or undecodable audio (including a recognizer
            reject) or a bad parameter. A recognizer outage returns 503 directly
            with a Retry-After rather than via APIError.
    """
    if x_sotto_contract is not None and x_sotto_contract != CONTRACT_VERSION:
        raise _reject(
            426,
            f"unsupported audio contract version '{x_sotto_contract}'; this service speaks "
            f"{CONTRACT_VERSION}",
            code="contract_version_mismatch",
            type_="invalid_request_error",
        )

    config = load_stt_config()
    content_type = request.headers.get("content-type", "")
    if config.stream and _is_streamed_uplink(content_type) and hasattr(stt, "transcribe_stream"):
        return await _stream_uplink(request, stt, config.model, content_type)  # type: ignore[arg-type]

    response_format, params = await _read_uplink(request, config.model)

    # The phone discards a false trigger before it sends, so an empty body means
    # nothing decodable arrived (audio.md section 4). Reject before calling the
    # recognizer rather than round-tripping empty audio.
    if not params.audio:
        raise _reject(
            422,
            "no decodable audio in the uplink body",
            code="audio_undecodable",
            type_="invalid_request_error",
        )

    try:
        transcript = await stt.transcribe(params)
    except SttBadAudioError as exc:
        raise _bad_audio_error(exc) from exc
    except SttUnavailableError as exc:
        return _unavailable_response(exc)

    return _serialize(transcript, response_format)


class SpeechRequest(BaseModel):
    """The ``POST /v1/audio/speech`` request body (audio.md section 6.1).

    A malformed body (missing ``input``, an unknown ``response_format``, or a
    ``speed`` out of range) fails schema validation and is re-wrapped as a 422 by
    the shared error handlers, so the endpoint validates only what the schema
    cannot express (a blank ``input``).

    Arguments:
        model: TTS model tag, placeholder-safe. Empty resolves to the default.
        input: Text to speak. Plain speech only, no markdown.
        voice: Voice id to synthesize with. Empty resolves to the default voice.
        response_format: Output container/codec. ``opus`` returns Ogg/Opus.
        speed: Playback rate multiplier, 0.5 to 2.0.
        stream: When true (the loop default), audio flushes as synthesized.
        sample_rate: Output sample rate in Hz. Kokoro is native 24 kHz.
    """

    model: str = ""
    input: str = Field(min_length=1)
    voice: str = ""
    response_format: str = "opus"
    speed: float = Field(default=1.0, ge=0.5, le=2.0)
    stream: bool = True
    sample_rate: int = audio_contract.DOWNLINK.sample_rate


async def _stream_audio(
    first_chunk: bytes, *, has_audio: bool, source: AsyncIterator[bytes]
) -> AsyncIterator[bytes]:
    """Yield the eagerly-pulled first chunk, then proxy the rest of the source.

    The source is closed in a ``finally`` so a consumer that stops early (barge-in,
    audio.md section 7.3) or a mid-stream fault tears down the synthesizer
    connection promptly rather than leaving it for garbage collection. The source
    may be any AsyncIterator; its ``aclose`` is called only when present.

    Arguments:
        first_chunk: The chunk already pulled from the source to surface upstream
            errors before the response status committed.
        has_audio: False when the source yielded nothing (a silent turn), so the
            first chunk is not re-emitted.
        source: The remaining synthesizer audio stream.

    Yields:
        Audio bytes in order, the container header first.
    """
    try:
        if has_audio:
            yield first_chunk
        async for chunk in source:
            yield chunk
    finally:
        aclose = getattr(source, "aclose", None)
        if aclose is not None:
            await aclose()


def _validate_speech_format(fmt: str) -> str:
    """Return the TTS response format, rejecting unknown ones (audio.md 6.1).

    Arguments:
        fmt: The requested output format.

    Returns:
        The validated format.

    Raises:
        APIError: 422 when the format is not one of the enumerated set.
    """
    if fmt not in _TTS_MEDIA_TYPES:
        raise _reject(
            422,
            f"response_format '{fmt}' is not one of opus, pcm, wav, flac",
            code="invalid_response_format",
            type_="invalid_request_error",
        )
    return fmt


@router.post("/v1/audio/speech")
async def speech(
    body: SpeechRequest,
    tts: TtsClient = Depends(get_tts_client),
    x_sotto_contract: str | None = Header(default=None),
) -> Response:
    """Synthesize speech and stream it back (audio.md section 6).

    Takes plain text and a selectable voice, resolves the model and voice defaults
    from config, and proxies the synthesizer's chunked audio straight through so
    the client can begin playback on the first chunk (the container header arrives
    before any audio). An upstream failure surfaces before the response status is
    chosen, so a cold synthesizer still returns a clean 503 rather than a truncated
    200.

    Arguments:
        body: The parsed synthesis request.
        tts: The synthesizer client, injected via dependency for testability.
        x_sotto_contract: The audio wire contract version the caller implements.

    Returns:
        A streaming ``audio/*`` response in the requested format.

    Raises:
        APIError: 426 on a contract-version mismatch, 422 for a blank input, an
            unknown response format, or a synthesizer reject. A synthesizer outage
            returns 503 directly with a Retry-After rather than via APIError.
    """
    if x_sotto_contract is not None and x_sotto_contract != CONTRACT_VERSION:
        raise _reject(
            426,
            f"unsupported audio contract version '{x_sotto_contract}'; this service speaks "
            f"{CONTRACT_VERSION}",
            code="contract_version_mismatch",
            type_="invalid_request_error",
        )

    response_format = _validate_speech_format(body.response_format)
    if not body.input.strip():
        raise _reject(
            422,
            "input must not be blank",
            code="invalid_input",
            type_="invalid_request_error",
        )

    config = load_tts_config()
    params = SpeakRequest(
        input=body.input,
        model=body.model or config.model,
        voice=body.voice or config.voice,
        response_format=response_format,
        speed=body.speed,
        stream=body.stream,
        sample_rate=body.sample_rate,
    )

    # Pull the first chunk eagerly so an upstream fault (a reject or an outage)
    # surfaces before the response status is committed. Once the header is on the
    # wire the status is fixed, so the synthesizer must speak or fail here.
    stream = tts.speak(params)
    try:
        first_chunk = await anext(stream)
        has_audio = True
    except StopAsyncIteration:
        # The synthesizer produced no audio (for example a silent turn); still a
        # valid 200 with an empty body.
        has_audio = False
        first_chunk = b""
    except TtsBadRequestError as exc:
        # The synthesizer understood the request and rejected it: terminal, so 422
        # with no Retry-After. Retrying the same request will fail again.
        logger.info("TTS rejected the request: %s", exc)
        raise _reject(
            422,
            "the text could not be synthesized",
            code="synthesis_failed",
            type_="invalid_request_error",
        ) from exc
    except TtsUnavailableError as exc:
        # A cold or crashed synthesizer is transient: signal 503 with Retry-After
        # so the client backs off and retries. Returned directly rather than via
        # APIError so the retry hint rides the response.
        logger.warning("TTS backend unavailable: %s", exc)
        return JSONResponse(
            status_code=503,
            headers={"Retry-After": str(_RETRY_AFTER_SECONDS), _CONTRACT_HEADER: CONTRACT_VERSION},
            content=error_body(
                "the speech synthesizer is not available",
                type_="upstream_error",
                param=None,
                code="tts_model_unavailable",
            ),
        )

    return StreamingResponse(
        _stream_audio(first_chunk, has_audio=has_audio, source=stream),
        media_type=_TTS_MEDIA_TYPES[response_format],
        headers={_CONTRACT_HEADER: CONTRACT_VERSION},
    )
