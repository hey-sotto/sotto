# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors

"""The fused voice turn: STT to the LLM to TTS in one server-side pipeline.

``POST /v1/voice/turn`` and ``GET /v1/voice/turn/{turn_id}/audio`` implement the
live loop of docs/specs/audio.md section 7. The perceived-latency win comes from
co-locating recognition, reasoning, and synthesis on the Mac: the first sentence
is handed to TTS and spoken while the model is still generating, so audio starts
long before the reply is complete. Splitting that across phone round trips would
reintroduce the latency the design exists to remove.

A turn is two concurrent HTTP requests over the tunnel, correlated by a
client-minted ``turn_id``:

- The audio downlink ``GET`` is opened first. The server holds it open and streams
  Ogg/Opus (audio.md sections 3.2, 6.2) as each synthesized sentence is ready.
- The drive ``POST`` carries the live uplink Opus stream and returns an SSE control
  stream: one ``transcript``, then the assistant ``text.delta`` runs, then the
  ``audio.mark`` caption markers, then one ``done`` and the ``[DONE]`` sentinel.

The two streams are joined in-process by a :class:`VoiceTurnRegistry`: the ``GET``
registers a :class:`VoiceTurnChannel` and drains its audio queue to the wire; the
``POST`` looks the channel up, pushes synthesized audio into it, and emits the SSE
events. A ``POST`` whose ``GET`` has not arrived within the correlation window is
aborted with 409 (audio.md section 7). Closing the ``GET`` early sets the channel's
abort flag, which stops synthesis (barge-in, audio.md section 7.3).

The HTTP layer stays thin: recognition, reasoning, and synthesis live behind their
injected clients (the STT and TTS clients from :mod:`orchestrator.audio`, the model
client and the selected model from :mod:`orchestrator.main`), so this module owns only the
two-stream choreography and the SSE framing, and runs deterministically in tests
against the scripted fakes. Peer authentication is the iroh identity enforced at
the sidecar; these endpoints introduce no token and never return 401/403.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from collections.abc import AsyncGenerator, AsyncIterator
from contextlib import aclosing, suppress

from fastapi import APIRouter, Depends, Header, Request
from fastapi.responses import Response, StreamingResponse

from orchestrator import audio_contract
from orchestrator.activity import ActivityCollector
from orchestrator.agent import current_turn_now, run_agent_turn
from orchestrator.audio import get_stt_client, get_tts_client
from orchestrator.config import load_tools_config
from orchestrator.errors import APIError
from orchestrator.memory_policy import MemoryOverrides
from orchestrator.model.types import (
    ActivityUpdate,
    AssistantTextDelta,
    ModelClient,
    ModelMessage,
    TurnCompleted,
    TurnContext,
)
from orchestrator.model_usage import model_usage
from orchestrator.ogg import OggOpusConcatenator
from orchestrator.store import Message
from orchestrator.stt.types import (
    SttBadAudioError,
    SttClient,
    SttUnavailableError,
    TranscribeRequest,
)
from orchestrator.tts.types import (
    SpeakRequest,
    TtsBadRequestError,
    TtsClient,
    TtsUnavailableError,
)
from orchestrator.turn_tools import apply_turn_tools, normalize_peer

logger = logging.getLogger(__name__)

router = APIRouter()

CONTRACT_VERSION = audio_contract.CONTRACT_VERSION
_CONTRACT_HEADER = audio_contract.CONTRACT_HEADER
# Rebound at module scope (not a `from` import of the int) so a test can shrink the
# correlation window without patching the contract module for every caller.
TURN_CORRELATION_TIMEOUT_S: float = audio_contract.TURN_CORRELATION_TIMEOUT_S
_DOWNLINK = audio_contract.DOWNLINK
_SSE_DONE_SENTINEL = audio_contract.SSE_DONE_SENTINEL

_OGG_PREFIX = "audio/ogg"

# Ceiling on synthesized-but-undrained downlink audio held in a turn's channel. A
# healthy reader keeps the resident bytes near zero; only a stalled-but-open reader
# accumulates, so this bounds memory from a slow or wedged downlink (a slow/compromised
# phone) by aborting the turn once it is exceeded, rather than buffering the whole reply
# unbounded. At the 32 kbps downlink bitrate this is minutes of audio, far more than any
# single turn a healthy client leaves unread.
MAX_DOWNLINK_BUFFER_BYTES = 8 * 1024 * 1024

# Estimated speaking rate for the ``audio_ms_offset`` caption marker. The
# orchestrator concatenates Opus pages without decoding them, so it cannot know a
# sentence's exact rendered duration; the offset is a best-effort estimate from
# text length (audio.md section 7.2: the marks let the UI sync captions to speech,
# they are not a sample-accurate clock). Roughly 14 characters per second is a
# typical English speaking pace; ``speed`` scales it.
_SPEECH_CHARS_PER_SEC = 14.0

# A sentence boundary is a run of terminators followed by whitespace. Requiring the
# trailing whitespace is what makes the split safe to stream: a terminator at the
# very end of the buffer may still be mid-token (an abbreviation, a decimal), so it
# waits for the next feed or the final flush rather than splitting eagerly.
_BOUNDARY = re.compile(r"[.!?]+(?=\s)")


class SentenceSplitter:
    """Split a streamed token run into whole sentences with absolute char spans.

    The fused turn pipes LLM text into TTS one sentence at a time (audio.md section
    7). This accumulates deltas and yields each complete sentence as soon as its
    boundary arrives, so synthesis of sentence N starts while the model is still
    emitting sentence N+1. Offsets are absolute positions in the full assistant
    text (the concatenation of every fed delta) so an ``audio.mark`` maps a spoken
    sentence back to its characters in the reply.
    """

    def __init__(self) -> None:
        self._buf = ""
        # Absolute offset in the full assistant text of ``self._buf[0]``.
        self._base = 0

    def feed(self, text: str) -> list[tuple[int, int, str]]:
        """Append a delta and return any newly-completed sentences.

        Arguments:
            text: The next run of assistant text.

        Returns:
            A list of ``(char_start, char_end, sentence)`` tuples, one per sentence
            that completed on this feed. ``sentence`` is stripped of surrounding
            whitespace and the span covers exactly those characters in the full
            text. An empty list means the buffer holds only an incomplete sentence.
        """
        self._buf += text
        out: list[tuple[int, int, str]] = []
        while True:
            match = _BOUNDARY.search(self._buf)
            if match is None:
                break
            end = match.end()
            sentence = self._buf[:end]
            span = self._span(sentence)
            if span is not None:
                out.append(span)
            # Consume the sentence and any whitespace between it and the next.
            consumed = end
            while consumed < len(self._buf) and self._buf[consumed].isspace():
                consumed += 1
            self._base += consumed
            self._buf = self._buf[consumed:]
        return out

    def flush(self) -> tuple[int, int, str] | None:
        """Return the remaining buffered text as a final sentence, if any.

        Called once the model has finished so a reply with no trailing punctuation,
        or a final clause after the last terminator, is still synthesized.

        Returns:
            The final ``(char_start, char_end, sentence)`` tuple, or None when the
            buffer holds only whitespace.
        """
        span = self._span(self._buf)
        self._base += len(self._buf)
        self._buf = ""
        return span

    def _span(self, raw: str) -> tuple[int, int, str] | None:
        """Map a raw buffer prefix to its stripped sentence and absolute span."""
        stripped = raw.strip()
        if not stripped:
            return None
        lead = len(raw) - len(raw.lstrip())
        start = self._base + lead
        return start, start + len(stripped), stripped


class VoiceTurnChannel:
    """The in-process join between a turn's audio downlink and its drive.

    The drive ``POST`` pushes synthesized audio onto :attr:`queue`; the audio
    ``GET`` drains it to the wire. :attr:`get_attached` lets the ``POST`` wait for
    its downlink to arrive (audio.md section 7 correlation), :attr:`drive_attached`
    lets the ``GET`` bound its correlation wait so it never blocks forever on a turn
    whose drive never arrives, and :attr:`aborted` carries the barge-in signal from a
    downlink the client closed early (or a stalled reader) back to the synthesis loop
    (section 7.3).

    The queue itself stays unbounded so a push never blocks the synthesis worker, but
    the resident synthesized-but-undrained bytes are tracked and capped: a reader that
    opens the downlink and then stalls trips :attr:`aborted` once the buffered audio
    exceeds :data:`MAX_DOWNLINK_BUFFER_BYTES`, so a wedged downlink cannot exhaust
    memory (defense against a slow or compromised phone).
    """

    def __init__(self, max_buffer_bytes: int = MAX_DOWNLINK_BUFFER_BYTES) -> None:
        self.queue: asyncio.Queue[bytes | None] = asyncio.Queue()
        self.get_attached = asyncio.Event()
        self.drive_attached = asyncio.Event()
        self.aborted = asyncio.Event()
        self._max_buffer_bytes = max_buffer_bytes
        self._buffered_bytes = 0

    async def put(self, chunk: bytes) -> None:
        """Enqueue one audio chunk for the downlink, capping resident buffered bytes.

        A push onto an already-aborted channel is dropped so a stalled reader stops
        accumulating audio. Crossing the buffered-bytes ceiling trips the abort flag,
        which the synthesis loop observes and stops feeding.

        Arguments:
            chunk: The audio bytes to enqueue.
        """
        if self.aborted.is_set():
            return
        self._buffered_bytes += len(chunk)
        await self.queue.put(chunk)
        if self._buffered_bytes > self._max_buffer_bytes:
            self.aborted.set()

    def note_drained(self, size: int) -> None:
        """Account for bytes the downlink has written to the wire.

        Arguments:
            size: The number of bytes just yielded to the client.
        """
        self._buffered_bytes -= size

    async def close(self) -> None:
        """Signal end of downlink audio with the sentinel."""
        await self.queue.put(None)


class VoiceTurnRegistry:
    """Correlate the two HTTP streams of a turn by their client-minted id.

    Either request may arrive first, so lookups create the channel on demand under
    a lock. The channel is removed once its downlink completes or is abandoned.
    """

    def __init__(self) -> None:
        self._turns: dict[str, VoiceTurnChannel] = {}
        self._lock = asyncio.Lock()

    async def get_or_create(self, turn_id: str) -> VoiceTurnChannel:
        """Return the channel for a turn, creating it if this is the first side."""
        async with self._lock:
            channel = self._turns.get(turn_id)
            if channel is None:
                channel = VoiceTurnChannel()
                self._turns[turn_id] = channel
            return channel

    def remove(self, turn_id: str) -> None:
        """Drop a turn's channel. Idempotent, so both sides may clean up."""
        self._turns.pop(turn_id, None)


# Process-wide registry shared by the GET and POST handlers of one turn.
_registry = VoiceTurnRegistry()


def get_model_client() -> ModelClient:
    """Provide the process-wide model client for the voice turn.

    Delegates to :mod:`orchestrator.main` lazily so this module does not import the
    app at load time (which would be circular). Overridden in tests via
    ``app.dependency_overrides`` to inject a deterministic fake.

    Returns:
        The configured model client.
    """
    from orchestrator import main

    return main.get_model_client()


def _estimate_speech_ms(text: str, speed: float) -> int:
    """Estimate a sentence's spoken duration in milliseconds (audio.md 7.2)."""
    return round(len(text) / (_SPEECH_CHARS_PER_SEC * speed) * 1000)


async def synthesize_sentence(
    tts: TtsClient,
    channel: VoiceTurnChannel,
    sentence: str,
    *,
    char_start: int,
    char_end: int,
    sentence_index: int,
    audio_ms_offset: int,
    voice: str,
    speed: float,
    concat: OggOpusConcatenator | None = None,
) -> dict[str, object] | None:
    """Synthesize one sentence, stream its audio to the downlink, return its mark.

    Pushes the synthesized Opus bytes onto the channel as they arrive so the phone
    can begin playback on the first chunk, then returns the ``audio.mark`` payload
    the caller buffers for the SSE stream. Honors barge-in: if the downlink is
    aborted before or during synthesis, it stops pushing audio and returns None so
    the caller emits no mark for an unspoken sentence (audio.md section 7.3).

    Each sentence's Opus bytes are routed through ``concat`` so the per-sentence
    Ogg/Opus streams fuse into one continuous logical bitstream on the downlink
    (audio.md section 6.2), rather than a chained stream with a fresh ``OpusHead``
    per sentence that a single-stream decoder would choke on. When ``concat`` is
    omitted a private one is used, so a standalone call still produces a valid
    single-sentence stream.

    Arguments:
        tts: The synthesizer client.
        channel: The turn's audio channel; synthesized bytes are pushed here.
        sentence: The plain-speech sentence to synthesize.
        char_start: The sentence's start offset in the full assistant text.
        char_end: The sentence's end offset in the full assistant text.
        sentence_index: The zero-based index of this sentence in the reply.
        audio_ms_offset: The estimated downlink offset where this sentence begins.
        voice: The voice id to synthesize with.
        speed: The playback rate multiplier.
        concat: The turn's downlink concatenator, shared across sentences. A private
            one is created when omitted.

    Returns:
        The ``audio.mark`` payload for this sentence, or None if the turn was
        aborted (barge-in) and the sentence was not spoken.
    """
    if channel.aborted.is_set():
        return None
    if concat is None:
        concat = OggOpusConcatenator()
    request = SpeakRequest(
        input=sentence,
        voice=voice,
        response_format="opus",
        speed=speed,
        stream=True,
        sample_rate=_DOWNLINK.sample_rate,
    )
    for out in concat.begin_sentence():
        if channel.aborted.is_set():
            return None
        await channel.put(out)
    stream = tts.speak(request)
    try:
        async for chunk in stream:
            if channel.aborted.is_set():
                return None
            for out in concat.feed(chunk):
                await channel.put(out)
    finally:
        aclose = getattr(stream, "aclose", None)
        if aclose is not None:
            await aclose()
    return {
        "sentence_index": sentence_index,
        "char_start": char_start,
        "char_end": char_end,
        "audio_ms_offset": audio_ms_offset,
    }


def _sse_event(event: str, data: dict[str, object]) -> str:
    """Frame one named SSE event with a compact JSON payload (audio.md 7.2)."""
    return f"event: {event}\ndata: {json.dumps(data, separators=(',', ':'))}\n\n"


def _reject(status_code: int, message: str, *, code: str) -> APIError:
    """Build an APIError for a pre-stream voice-turn contract violation."""
    return APIError(
        status_code=status_code,
        message=message,
        type_="invalid_request_error",
        code=code,
    )


def _check_contract(version: str | None) -> None:
    """Fail closed on an unimplemented contract version (audio.md preamble)."""
    if version is not None and version != CONTRACT_VERSION:
        raise _reject(
            426,
            f"unsupported audio contract version '{version}'; this service speaks "
            f"{CONTRACT_VERSION}",
            code="contract_version_mismatch",
        )


async def _audio_body(turn_id: str, channel: VoiceTurnChannel) -> AsyncIterator[bytes]:
    """Stream the downlink audio for a turn until the drive closes it.

    Drains the channel queue to the wire until the sentinel arrives. If the
    consumer disconnects first (barge-in), the sentinel is never reached, so the
    ``finally`` sets the abort flag that stops synthesis on the drive side and
    drops the channel (audio.md section 7.3).

    Before draining, the wait for the first byte is bounded by the correlation
    window: a downlink that no drive ever attaches to (a ``GET`` with no
    correlating ``POST``, or a ``POST`` that already timed out and dropped the
    channel) closes with EOF instead of blocking on the queue forever. Once a drive
    has attached, the drive owns the lifetime and always sends the sentinel, so no
    per-chunk timeout applies (a normal turn's first audio can trail STT and model
    latency well past the correlation window).

    Arguments:
        turn_id: The turn id, used to drop the channel on teardown.
        channel: The turn's audio channel.

    Yields:
        Ogg/Opus audio bytes in order, the container header first.
    """
    completed = False
    try:
        if not channel.drive_attached.is_set():
            try:
                await asyncio.wait_for(
                    channel.drive_attached.wait(), timeout=TURN_CORRELATION_TIMEOUT_S
                )
            except TimeoutError:
                # No drive correlated within the window: close the downlink cleanly
                # rather than leak this streaming response and its registry entry.
                completed = True
                return
        while True:
            chunk = await channel.queue.get()
            if chunk is None:
                completed = True
                return
            channel.note_drained(len(chunk))
            yield chunk
    finally:
        if not completed:
            channel.aborted.set()
        _registry.remove(turn_id)


@router.get("/v1/voice/turn/{turn_id}/audio")
async def voice_turn_audio(
    turn_id: str,
    x_sotto_contract: str | None = Header(default=None),
) -> Response:
    """Open the audio downlink for a turn (audio.md section 7.3).

    Registers the turn so its drive ``POST`` can correlate, then holds the response
    open and streams synthesized Ogg/Opus as sentences are ready. The registration
    happens in the handler (not the streaming body) so the drive's correlation wait
    is satisfied the moment this request is accepted, regardless of when the client
    starts reading the body.

    Arguments:
        turn_id: The client-minted turn id shared with the drive POST.
        x_sotto_contract: The audio wire contract version the caller implements.

    Returns:
        A chunked ``audio/ogg`` streaming response.

    Raises:
        APIError: 426 on a contract-version mismatch.
    """
    _check_contract(x_sotto_contract)
    channel = await _registry.get_or_create(turn_id)
    channel.get_attached.set()
    return StreamingResponse(
        _audio_body(turn_id, channel),
        media_type=_DOWNLINK.media_type,
        headers={_CONTRACT_HEADER: CONTRACT_VERSION},
    )


async def _as_live_turn(frames: AsyncGenerator[str]) -> AsyncIterator[str]:
    """Run a voice turn's stream as a live turn, from its first step to its end.

    The turn is live before speech recognition and memory recall, not only while it
    holds the model, since recall's embedding request goes to the same Ollama a
    background job would be using (orchestrator.background_work). The mark ends
    however the stream ends, a client disconnect included.

    Arguments:
        frames: The turn's server-sent event frames.

    Yields:
        The same frames.
    """
    from orchestrator import main

    async with main.background_work.live_turn(), aclosing(frames) as stream:
        async for frame in stream:
            yield frame


async def _drive_turn(
    *,
    channel: VoiceTurnChannel,
    audio: bytes,
    content_type: str,
    stt: SttClient,
    tts: TtsClient,
    model_client: ModelClient,
    chat_id: str,
    stt_model: str,
    voice: str,
    speed: float,
    peer_id: str | None,
    project_id: str | None,
    project_instructions: str | None,
    memory_overrides: MemoryOverrides,
) -> AsyncGenerator[str]:
    """Drive one turn: STT, then the LLM streamed into per-sentence TTS.

    Emits the fixed SSE sequence (audio.md section 7.2): one ``transcript``, the
    assistant ``text.delta`` runs, the buffered ``audio.mark`` markers, then
    ``done`` and the ``[DONE]`` sentinel. Completed sentences are handed to a
    dedicated synthesis worker so TTS runs concurrently with generation (the model
    keeps producing sentence N+1 while sentence N is being synthesized and spoken),
    while the marks are emitted after the text so the SSE order is fixed even though
    synthesis overlaps generation. A failure at any stage emits an ``error`` event
    and closes the downlink without a ``done``, so the absence of ``[DONE]`` is the
    client's definitive failure signal.

    The user transcript and the assistant reply are persisted to the store before
    ``done``, mirroring the chat path (data-and-rest.md section 6).

    Arguments:
        channel: The turn's audio channel, shared with the correlated audio GET.
        audio: The uplink utterance bytes (the whole endpointed Opus stream).
        content_type: The uplink body's content type (``audio/ogg; codecs=opus``).
        stt: The recognizer client.
        tts: The synthesizer client.
        model_client: The model client the agent loop reasons with.
        chat_id: The chat the turn is appended to.
        stt_model: The STT model tag to transcribe with.
        voice: The voice id to synthesize the reply with.
        speed: The playback rate multiplier.
        peer_id: The verified iroh peer that drove the turn, for audit attribution.
        project_id: The owning project's id, or None for the default project.
        project_instructions: The project's system instructions, or None.

    Yields:
        Server-sent event frames in the fixed audio.md section 7.2 order.
    """
    from orchestrator import main

    splitter = SentenceSplitter()
    concat = OggOpusConcatenator()
    marks: list[dict[str, object]] = []
    parts: list[str] = []
    audio_ms = 0
    sentence_index = 0
    finish_reason = "stop"

    # A dedicated worker drains completed sentence spans and synthesizes them so the
    # model keeps generating while TTS renders the previous sentence: generation and
    # synthesis overlap rather than serialize on the turn's critical path (audio.md
    # section 7). The worker is the single owner of the mark/offset bookkeeping, so it
    # stays ordered without a lock.
    span_queue: asyncio.Queue[tuple[int, int, str] | None] = asyncio.Queue()
    synth_failed = False
    worker: asyncio.Task[None] | None = None

    async def synth(span: tuple[int, int, str]) -> bool:
        """Synthesize one sentence span, buffering its mark. Return False to stop."""
        nonlocal audio_ms, sentence_index
        char_start, char_end, sentence = span
        mark = await synthesize_sentence(
            tts,
            channel,
            sentence,
            char_start=char_start,
            char_end=char_end,
            sentence_index=sentence_index,
            audio_ms_offset=audio_ms,
            voice=voice,
            speed=speed,
            concat=concat,
        )
        if mark is None:
            return False
        marks.append(mark)
        audio_ms += _estimate_speech_ms(sentence, speed)
        sentence_index += 1
        return True

    async def synth_worker() -> None:
        """Synthesize queued sentence spans in order until the sentinel or a stop."""
        nonlocal synth_failed
        while True:
            span = await span_queue.get()
            if span is None:
                return
            try:
                proceed = await synth(span)
            except (TtsBadRequestError, TtsUnavailableError) as exc:
                logger.warning("voice turn synthesis failed: %s", exc)
                synth_failed = True
                return
            if not proceed:
                # Barge-in: the downlink was aborted mid-synthesis (audio.md 7.3).
                return

    # The finally guarantees the downlink is released however the turn ends (success,
    # a handled STT/TTS fault, barge-in, or an unexpected error), so the correlated
    # audio GET always receives EOF and never hangs waiting on the channel queue.
    try:
        # STT: the phone owns endpointing (audio.md section 4), so the whole
        # utterance has already arrived; transcribe it. A recognizer fault after the
        # stream committed a 200 is an SSE error event, not an HTTP status (7.2).
        try:
            transcript = await stt.transcribe(
                TranscribeRequest(audio=audio, content_type=content_type, model=stt_model)
            )
        except (SttBadAudioError, SttUnavailableError) as exc:
            logger.info("voice turn STT failed: %s", exc)
            yield _sse_event(
                "error", {"code": "stt_failed", "message": "the audio could not be transcribed"}
            )
            return

        yield _sse_event(
            "transcript",
            {
                "text": transcript.text,
                "language": transcript.language,
                "duration": transcript.duration,
            },
        )

        ctx = TurnContext(
            chat_id=chat_id,
            project_id=project_id,
            history=[ModelMessage(role="user", content=transcript.text)],
            enabled_tools=[],
            disabled_tools=[],
            project_instructions=project_instructions,
            # Read before the turn is recorded on the chat (after the reply), the
            # same session rule a text turn follows (agent-loop.md 7).
            project_notes=main.session_notes_block(project_id, chat_id, record=True),
            voice=True,
            now=current_turn_now(),
        )
        # Tools, confirm overrides, and the peer come from the same layered policy a
        # text turn reads (tools.md 4.2), so the two paths cannot drift.
        apply_turn_tools(
            ctx,
            main.store,
            project_id=project_id,
            chat_id=chat_id,
            peer_id=peer_id,
            web_search_configured=load_tools_config().searxng_url is not None,
            dispatch_enabled=main._tool_dispatcher is not None,
            caps_lookup=main._caps_report,
        )
        # Recall the turn's relevant global memories, symmetric with the text path
        # (main._recall_memories): best-effort, scope-filtered, and off by default,
        # so a voice turn recalls exactly what a text turn in the same project would.
        # They ride the transcript's turn note, not the system message.
        ctx.memories = await main._recall_memories(ctx, memory_overrides)
        # The reply holds the model it read until generation ends, so a switch
        # meanwhile defers unloading it (see orchestrator.model_usage). The hold is
        # taken in the same step as the read, with no await between them.
        model = main.selected_model()

        collector = ActivityCollector()
        worker = asyncio.create_task(synth_worker())
        async with (
            model_usage.hold(model),
            aclosing(
                run_agent_turn(
                    ctx,
                    client=model_client,
                    model=model,
                    dispatcher=main._tool_dispatcher,
                    audit=main._audit_log,
                )
            ) as events,
        ):
            async for event in events:
                if isinstance(event, AssistantTextDelta):
                    if not event.text:
                        continue
                    parts.append(event.text)
                    yield _sse_event("text.delta", {"delta": event.text})
                    if channel.aborted.is_set() or synth_failed:
                        break
                    for span in splitter.feed(event.text):
                        await span_queue.put(span)
                elif isinstance(event, ActivityUpdate):
                    collector.add(event.item)
                elif isinstance(event, TurnCompleted):
                    finish_reason = event.finish_reason

        # Synthesize the trailing clause (a reply with no final terminator) only on
        # the clean path; a failed or barged-in turn is not extended.
        if finish_reason != "error" and not channel.aborted.is_set() and not synth_failed:
            tail = splitter.flush()
            if tail is not None:
                await span_queue.put(tail)
        # Stop the worker and wait for the queued sentences to finish synthesizing so
        # every mark is buffered and every page is on the channel before the marks and
        # done events are emitted.
        await span_queue.put(None)
        await worker
        worker = None

        if synth_failed:
            yield _sse_event(
                "error",
                {"code": "synthesis_failed", "message": "the reply could not be synthesized"},
            )
            return

        # A backend that failed mid-generation yields finish_reason "error"
        # (agent-loop section 6): surface it and stop without done, so the turn is
        # never persisted or reported complete.
        if finish_reason == "error":
            yield _sse_event(
                "error",
                {
                    "code": "generation_failed",
                    "message": "the model backend did not complete the turn",
                },
            )
            return

        # Barge-in (audio.md section 7.3): the client closed the downlink mid-turn.
        # Do not persist a truncated reply or emit done; the absence of [DONE] is the
        # client's abort signal.
        if channel.aborted.is_set():
            return

        # Close the fused downlink bitstream: flush the final page (its EOS) now that
        # every sentence has been synthesized into one continuous stream.
        for out in concat.finish():
            await channel.put(out)

        # The caption marks trail all text (audio.md section 7.2), even though their
        # audio was streamed during generation.
        for mark in marks:
            yield _sse_event("audio.mark", mark)

        # Persist the user transcript and the assistant reply together, right before
        # done (audio.md section 7.2). Writing the pair only on a completed turn means
        # an earlier failure never leaves a dangling user message with no reply.
        assistant_text = "".join(parts)
        main.store.append_message(chat_id, Message(role="user", content=transcript.text))
        main.store.append_message(
            chat_id,
            Message(
                role="assistant",
                content=assistant_text,
                activity=main._turn_activity(collector, model),
            ),
        )
        # The fused path is the app's own voice mode, never the wake overlay, so the
        # turn counts as an app turn (api.md 7.8): it promotes a hidden chat. An empty
        # transcript is no user turn, as on the completion path, so it counts nothing.
        if transcript.text:
            main.record_user_turn(chat_id, origin="app")

        yield _sse_event(
            "done",
            {
                "finish_reason": finish_reason,
                "assistant_text": assistant_text,
                "chat_id": chat_id,
            },
        )
        yield f"data: {_SSE_DONE_SENTINEL}\n\n"
    except Exception:
        # An unexpected fault (a store write, model selection, the model client) must not
        # leave the SSE consumer without a signal or the downlink without EOF. Emit a
        # generic error; the finally releases the channel.
        logger.exception("voice turn failed unexpectedly")
        yield _sse_event(
            "error", {"code": "turn_failed", "message": "the turn could not be completed"}
        )
    finally:
        # Tear down a still-running synthesis worker (an unexpected fault or an early
        # return) before releasing the channel, so no orphaned task keeps synthesizing.
        if worker is not None and not worker.done():
            worker.cancel()
            with suppress(asyncio.CancelledError):
                await worker
        await channel.close()


@router.post("/v1/voice/turn")
async def voice_turn(
    request: Request,
    stt: SttClient = Depends(get_stt_client),
    tts: TtsClient = Depends(get_tts_client),
    model_client: ModelClient = Depends(get_model_client),
    x_sotto_contract: str | None = Header(default=None),
) -> Response:
    """Drive one spoken turn and return its SSE control stream (audio.md section 7).

    Correlates with the turn's audio ``GET`` by the client-minted ``turn_id``, reads
    the uplink utterance, then returns an SSE stream that transcribes, reasons, and
    synthesizes: the transcript, the assistant text deltas, the caption marks, and
    the terminal done. The synthesized audio itself rides the ``GET`` downlink, not
    this response.

    Arguments:
        request: The incoming request; the raw body is the uplink Opus stream and
            the turn parameters ride the query string.
        stt: The recognizer client, injected for testability.
        tts: The synthesizer client, injected for testability.
        model_client: The model client, injected for testability.
        x_sotto_contract: The audio wire contract version the caller implements.

    Returns:
        A ``text/event-stream`` SSE response.

    Raises:
        APIError: 426 on a contract-version mismatch, 415 for a non-Opus uplink,
            400 for a missing ``turn_id``, 409 when no audio ``GET`` correlates
            within the window, 422 for an empty uplink, and the routing 404s.
    """
    _check_contract(x_sotto_contract)

    content_type = request.headers.get("content-type", "")
    if not content_type.startswith(_OGG_PREFIX):
        raise _reject(
            415,
            "voice-turn uplink must be audio/ogg; codecs=opus",
            code="unsupported_uplink_format",
        )

    turn_id = request.query_params.get("turn_id")
    if not turn_id:
        raise _reject(400, "turn_id query parameter is required", code="missing_turn_id")

    # Correlate with the audio downlink. The client opens the GET first, so this
    # normally returns at once; the window guards against a drive with no downlink
    # (audio.md section 7): abort with 409 rather than hang.
    channel = await _registry.get_or_create(turn_id)
    try:
        await asyncio.wait_for(channel.get_attached.wait(), timeout=TURN_CORRELATION_TIMEOUT_S)
    except TimeoutError as exc:
        _registry.remove(turn_id)
        raise _reject(
            409,
            "no audio downlink correlated with this turn_id within the window",
            code="turn_correlation_timeout",
        ) from exc

    # The drive has correlated: tell the downlink so its own correlation wait ends and
    # it drains the channel rather than timing out. Every teardown path below still
    # closes the channel, so the GET always receives EOF.
    channel.drive_attached.set()

    audio = await request.body()
    if not audio:
        _registry.remove(turn_id)
        await channel.close()
        raise _reject(422, "no decodable audio in the uplink body", code="audio_undecodable")

    from orchestrator import main
    from orchestrator.config import load_stt_config, load_tts_config

    query = request.query_params
    # Resolution can 404 on an unknown project/chat. That happens after the downlink
    # has attached, so a raise here must tear the turn down like the 409/422 paths
    # above, or the correlated audio GET hangs on an empty queue and the registry
    # entry leaks.
    try:
        project, chat_id = main.resolve_project_chat(
            _query_id(query.get("project_id")), _query_id(query.get("chat_id")), origin="app"
        )
        stt_config = load_stt_config()
        tts_config = load_tts_config()
        voice = query.get("voice") or tts_config.voice
    except APIError:
        _registry.remove(turn_id)
        await channel.close()
        raise

    body = _as_live_turn(
        _drive_turn(
            channel=channel,
            audio=audio,
            content_type=content_type,
            stt=stt,
            tts=tts,
            model_client=model_client,
            chat_id=chat_id,
            stt_model=query.get("stt_model") or stt_config.model,
            voice=voice,
            speed=1.0,
            peer_id=normalize_peer(request.headers.get(audio_contract.PEER_HEADER)),
            project_id=project.id,
            project_instructions=project.instructions,
            memory_overrides=project.memory_overrides,
        )
    )
    return StreamingResponse(
        body,
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
            _CONTRACT_HEADER: CONTRACT_VERSION,
            "X-Sotto-Project-Id": project.id,
            "X-Sotto-Chat-Id": chat_id,
        },
    )


def _query_id(value: str | None) -> str | None:
    """Treat a blank query id as absent so it falls back rather than 404ing."""
    if value is None:
        return None
    value = value.strip()
    return value or None
