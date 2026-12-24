// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.voice.macstt

import com.doyledit.sotto.diagnostics.DurationBucket
import com.doyledit.sotto.diagnostics.MacUploadEvent
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.DelicateCoroutinesApi
import kotlinx.coroutines.channels.Channel
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.launch
import kotlinx.coroutines.withTimeoutOrNull
import kotlinx.serialization.Serializable
import kotlinx.serialization.SerializationException
import kotlinx.serialization.json.Json
import java.util.concurrent.atomic.AtomicLong

/**
 * The Mac's answer to one upload: the HTTP status and the body read whole. [status] is [NO_STATUS]
 * when the link closed before the Mac said anything.
 *
 * [responseLatencyMillis] is the steady-state response latency: from the end of the body to the
 * first byte of the response, so it excludes dial and set-up. Null when it could not be measured
 * (the body did not end cleanly, or nothing answered).
 */
class UploadReply(val status: Int, val body: String, val responseLatencyMillis: Long? = null) {
    companion object {
        /** The [status] of an answer that carried no status line. */
        const val NO_STATUS = -1
    }
}

/** One open `POST /v1/audio/transcriptions` request whose body is being written. */
interface UploadStream {
    /** Write one body chunk. Throws on a link error. */
    suspend fun write(chunk: ByteArray)

    /**
     * End the body and read the Mac's answer. Safe to call after a failed [write]: it then only
     * reads whatever the Mac managed to say (an early `503`). Closes the connection when done.
     */
    suspend fun finish(): UploadReply

    /** Drop the connection without ending the body or waiting for an answer. The Mac frees its buffer. */
    fun abort()
}

/** Opens upload requests to the paired Mac. The production one is [TunnelingUploadTransport]. */
interface UploadTransport {
    /**
     * How long the last [open] took to dial and set up, in milliseconds, or null before one was
     * measured. This is not a link round trip and must never feed the 150 ms session gate: a cold
     * dial can be slow over a good link. A larger value never shortens a timeout.
     */
    val lastSetupMillis: Long?

    /**
     * Open the tunnel and send the request head, so the body can be written.
     *
     * Arguments:
     *     contentType: The uplink content type of the body.
     *
     * Returns:
     *     The open stream. Throws when the Mac cannot be reached.
     */
    suspend fun open(contentType: String): UploadStream
}

/** Where an upload says what happened: one content-free [MacUploadEvent] per upload, never audio or text. */
fun interface UploadLog {
    /** Record [event]. Must never block: it is called from whichever thread settles the upload. */
    fun record(event: MacUploadEvent)

    companion object {
        /** Discards everything. */
        val None = UploadLog {}
    }
}

/** Why an upload produced no text. */
enum class UploadFailure {
    /** The stream was not open one second after capture start. */
    OPEN_TIMEOUT,

    /** More than five seconds of audio were waiting. */
    QUEUE_OVERFLOW,

    /** The tunnel or the stream failed. */
    LINK_ERROR,

    /** The Mac answered with an error status other than 503. */
    HTTP_ERROR,

    /** The Mac answered 2xx with a body that is not a transcription. */
    BAD_RESPONSE,

    /** The encoder threw mid capture, so the body would have a hole. The connection is aborted. */
    ENCODER_ERROR,
}

/** How an upload ended, as one closed word for the diagnostics log. Mirrors [UploadResult]. */
enum class UploadOutcome {
    OK,
    EMPTY,
    REFUSED_503,
    CANCELLED,
    FAILED_OPEN_TIMEOUT,
    FAILED_QUEUE_OVERFLOW,
    FAILED_LINK_ERROR,
    FAILED_HTTP_ERROR,
    FAILED_BAD_RESPONSE,
    FAILED_ENCODER_ERROR,
}

/** What an upload came to. */
sealed interface UploadResult {
    /** The Mac's text and the audio duration it reported in seconds. */
    data class Ok(
        val text: String,
        val durationSeconds: Double,
        val responseLatencyMillis: Long? = null,
    ) : UploadResult

    /** The Mac heard nothing it could write down. */
    data object Empty : UploadResult

    /** The upload failed; the phone keeps its own text. */
    data class Failed(val reason: UploadFailure) : UploadResult

    /** The Mac is busy or has no model loaded; the next captures skip the upload for 30 s. */
    data object Refused503 : UploadResult

    /** The capture was cancelled; nothing was waited for. */
    data object Cancelled : UploadResult

    /** A fixed name for the log. */
    val outcome: UploadOutcome
        get() =
            when (this) {
                is Ok -> UploadOutcome.OK
                Empty -> UploadOutcome.EMPTY
                is Failed ->
                    when (reason) {
                        UploadFailure.OPEN_TIMEOUT -> UploadOutcome.FAILED_OPEN_TIMEOUT
                        UploadFailure.QUEUE_OVERFLOW -> UploadOutcome.FAILED_QUEUE_OVERFLOW
                        UploadFailure.LINK_ERROR -> UploadOutcome.FAILED_LINK_ERROR
                        UploadFailure.HTTP_ERROR -> UploadOutcome.FAILED_HTTP_ERROR
                        UploadFailure.BAD_RESPONSE -> UploadOutcome.FAILED_BAD_RESPONSE
                        UploadFailure.ENCODER_ERROR -> UploadOutcome.FAILED_ENCODER_ERROR
                    }
                Refused503 -> UploadOutcome.REFUSED_503
                Cancelled -> UploadOutcome.CANCELLED
            }
}

/** Where one upload is, for the caller and the outcome log. */
enum class UploadState {
    /** Waiting for the tunnel; chunks queue in memory. */
    OPENING,

    /** The request is open and chunks are being written. */
    OPEN,

    /** The body is ended and the Mac's answer is awaited. */
    CLOSING,

    /** Finished with an answer. */
    DONE,

    /** Dropped: not open after one second. */
    OPEN_TIMEOUT,

    /** Dropped: more than five seconds of audio queued. */
    QUEUE_OVERFLOW,

    /** Dropped: a link error. */
    FAILED,

    /** Cancelled by the capture. */
    CANCELLED,
}

/** What a capture is for. The caller states it, so [MacAudioUploader.begin] can enforce the confirmation exclusion. */
enum class UploadCaptureKind {
    /** Dictation or a spoken request: the Mac may transcribe it. */
    DICTATION,

    /** A spoken yes or no to a confirmation: stays on the phone (`docs/specs/audio.md` section 12.6). */
    CONFIRMATION,
}

/**
 * Starts the per-capture uploads to the Mac and remembers a refusal. Every upload for one phone
 * shares this object.
 *
 * Arguments:
 *     transport: Opens the requests.
 *     scope: Runs the upload workers. Give it a background dispatcher, never the audio thread.
 *     clock: Milliseconds on a clock that never steps back (the refusal memory reads it).
 *     log: Receives one event per upload.
 *     wallClock: Epoch milliseconds, for the event's timestamp.
 */
class MacAudioUploader(
    private val transport: UploadTransport,
    private val scope: CoroutineScope,
    private val clock: () -> Long,
    private val log: UploadLog = UploadLog.None,
    private val wallClock: () -> Long = System::currentTimeMillis,
) {
    private val refusedUntil = AtomicLong(Long.MIN_VALUE)

    /** How long the last upload took to dial and set up (not an RTT). Null before one was measured. */
    val lastSetupMillis: Long? get() = transport.lastSetupMillis

    /**
     * Start an upload at capture start.
     *
     * Arguments:
     *     contentType: The body's content type (from [MacUploadEncoder.contentType]).
     *     kind: What the capture is for. A [UploadCaptureKind.CONFIRMATION] never uploads.
     *     encoding: The format and reason the selector gave, for the log event.
     *
     * Returns:
     *     The upload, or null for a confirmation capture or while a recent `503` says to skip the Mac.
     */
    fun begin(
        contentType: String,
        kind: UploadCaptureKind,
        encoding: EncoderChoice = EncoderChoice(UploadCodec.PCM16, EncoderReason.NO_ENCODER),
    ): MacAudioUpload? {
        val skipped = kind == UploadCaptureKind.CONFIRMATION || clock() < refusedUntil.get()
        return if (skipped) {
            null
        } else {
            val hooks = UploadHooks(log, encoding, clock, wallClock)
            MacAudioUpload(transport, scope, contentType, hooks) { refusedUntil.set(clock() + REFUSAL_MEMORY_MS) }
        }
    }

    private companion object {
        const val REFUSAL_MEMORY_MS = 30_000L
    }
}

/** What an upload needs besides the transport to write its one log event. */
internal class UploadHooks(
    val log: UploadLog,
    val encoding: EncoderChoice,
    val clock: () -> Long,
    val wallClock: () -> Long,
)

/**
 * One capture's upload. It never blocks the caller: [offer] only queues, a worker writes.
 *
 * - The stream must be open within one second of creation, else the upload is dropped
 *   ([UploadState.OPEN_TIMEOUT]) and the capture goes on with the phone's own text.
 * - Chunks wait in memory while the tunnel opens, at most five seconds of audio. At the cap the
 *   upload is abandoned ([UploadState.QUEUE_OVERFLOW]); the oldest chunk is never dropped, because
 *   a body with a hole in it would decode to wrong text.
 * - A link error mid-upload fails the capture. There is no retry. So does an encoder error, which
 *   [failWith] reports: a body with a hole must not be ended as if complete, so the connection is aborted.
 * - [close] ends the body and returns the answer; [cancel] drops the connection without waiting.
 *   A caller that stops waiting (its response timeout) cancels the upload by cancelling [close].
 *
 * Audio lives only in the queue and the stream, in memory. Nothing is written to disk or logged.
 */
@Suppress("TooManyFunctions")
class MacAudioUpload internal constructor(
    private val transport: UploadTransport,
    scope: CoroutineScope,
    private val contentType: String,
    private val hooks: UploadHooks,
    private val onRefused: () -> Unit,
) {
    private class Queued(val bytes: ByteArray, val audioMillis: Long)

    private val queue = Channel<Queued>(Channel.UNLIMITED)
    private val queuedMillis = AtomicLong(0)
    private val result = CompletableDeferred<UploadResult>()
    private val mutableState = MutableStateFlow(UploadState.OPENING)
    private val capturedMillis = AtomicLong(0)
    private val bytes = AtomicLong(0)

    @Volatile private var chunks = 0

    @Volatile private var setupMillis: Long? = null

    @Volatile private var writeMillis: Long? = null

    @Volatile private var responseMillis: Long? = null

    @Volatile private var waitMillis: Long? = null
    private val job = scope.launch { run() }

    /** True while the chunk queue is still open for the transfer to read. A test seam. */
    @OptIn(DelicateCoroutinesApi::class)
    internal val holdsQueuedChunks: Boolean get() = !queue.isClosedForReceive

    /** Where the upload is. */
    val state: StateFlow<UploadState> get() = mutableState

    /**
     * Queue one encoded chunk. Never blocks.
     *
     * Arguments:
     *     chunk: The body bytes from the encoder.
     *     audioMillis: How much audio the chunk holds, for the five second cap.
     *
     * Returns:
     *     False when the upload no longer takes chunks (dropped, failed, cancelled or closed).
     */
    fun offer(
        chunk: ByteArray,
        audioMillis: Long,
    ): Boolean {
        if (result.isCompleted) return false
        // Captured length, counted before the cap, so an overflowing upload is still bucketed by what was spoken.
        capturedMillis.addAndGet(audioMillis)
        // This body queue cap (after encoding) is separate from the capture's sample queue cap (before encoding).
        val withinCap = queuedMillis.addAndGet(audioMillis) <= QUEUE_CAP_MS
        val queued = withinCap && queue.trySend(Queued(chunk, audioMillis)).isSuccess
        if (!queued) queuedMillis.addAndGet(-audioMillis)
        if (!withinCap) drop(UploadResult.Failed(UploadFailure.QUEUE_OVERFLOW), UploadState.QUEUE_OVERFLOW)
        return queued
    }

    /**
     * End the body and wait for the Mac's answer. If the caller stops waiting (its coroutine is
     * cancelled, as a response timeout does) the upload is cancelled and a late answer is discarded.
     */
    suspend fun close(): UploadResult {
        queue.close()
        return try {
            result.await()
        } catch (cancelled: CancellationException) {
            cancel()
            throw cancelled
        }
    }

    /** Drop the upload: the connection is closed without ending the body and no answer is awaited. */
    fun cancel() = drop(UploadResult.Cancelled, UploadState.CANCELLED)

    /**
     * Fail the upload from the capture side (the encoder threw, or too much audio waited before
     * the encoder). The connection is aborted so the Mac frees its buffer; the body is not ended.
     */
    fun failWith(reason: UploadFailure) {
        val state = if (reason == UploadFailure.QUEUE_OVERFLOW) UploadState.QUEUE_OVERFLOW else UploadState.FAILED
        drop(UploadResult.Failed(reason), state)
    }

    /** Settle as [outcome], stop taking chunks and stop the worker (which closes the connection). */
    private fun drop(
        outcome: UploadResult,
        state: UploadState,
    ) {
        settle(outcome, state)
        // Abnormal end: discard the buffered chunks now, nothing will drain them.
        queue.cancel()
        job.cancel()
    }

    private fun settle(
        outcome: UploadResult,
        state: UploadState,
    ) {
        if (!result.complete(outcome)) return
        mutableState.value = state
        hooks.log.record(
            MacUploadEvent(
                atMillis = hooks.wallClock(),
                encoder = hooks.encoding.codec,
                encoderReason = hooks.encoding.reason,
                bytes = bytes.get(),
                durationBucket = DurationBucket.of(capturedMillis.get()),
                outcome = outcome.outcome,
                setupMillis = setupMillis,
                writeMillis = writeMillis,
                responseMillis = responseMillis,
                waitMillis = waitMillis,
                chunks = chunks,
            ),
        )
    }

    private suspend fun run() {
        var stream: UploadStream? = null
        try {
            val dialStart = hooks.clock()
            stream = openStream() ?: return
            setupMillis = hooks.clock() - dialStart
            mutableState.value = UploadState.OPEN
            transfer(stream)
        } catch (cancelled: CancellationException) {
            stream?.abort()
            settle(UploadResult.Cancelled, UploadState.CANCELLED)
            throw cancelled
        }
    }

    /** The open stream, or null once the capture was dropped (not open in one second, or an open error). */
    @Suppress("TooGenericExceptionCaught", "SwallowedException")
    private suspend fun openStream(): UploadStream? {
        val opened =
            try {
                withTimeoutOrNull(OPEN_TIMEOUT_MS) { transport.open(contentType) }
            } catch (cancelled: CancellationException) {
                throw cancelled
            } catch (failure: Exception) {
                fail(null)
                return null
            }
        if (opened == null) drop(UploadResult.Failed(UploadFailure.OPEN_TIMEOUT), UploadState.OPEN_TIMEOUT)
        return opened
    }

    /** Write the queue to [stream] until [close] ends it, then read the answer. */
    @Suppress("TooGenericExceptionCaught", "SwallowedException")
    private suspend fun transfer(stream: UploadStream) {
        var finishing = false
        val reply =
            try {
                var firstWrite: Long? = null
                for (item in queue) {
                    firstWrite = firstWrite ?: hooks.clock()
                    stream.write(item.bytes)
                    queuedMillis.addAndGet(-item.audioMillis)
                    bytes.addAndGet(item.bytes.size.toLong())
                    chunks++
                }
                firstWrite?.let { writeMillis = hooks.clock() - it }
                mutableState.value = UploadState.CLOSING
                finishing = true
                val finishStart = hooks.clock()
                stream.finish().also { waitMillis = hooks.clock() - finishStart }
            } catch (cancelled: CancellationException) {
                throw cancelled
            } catch (failure: Exception) {
                fail(stream.takeUnless { finishing })
                return
            }
        answer(reply)
    }

    /** A link error. [stream] is read once for an early 503 the Mac sent before the write broke. */
    private suspend fun fail(stream: UploadStream?) {
        queue.cancel()
        val early = stream?.let { withTimeoutOrNull(EARLY_REPLY_MS) { earlyReply(it) } }
        stream?.abort()
        if (early?.status == HTTP_BUSY) {
            onRefused()
            settle(UploadResult.Refused503, UploadState.FAILED)
        } else {
            settle(UploadResult.Failed(UploadFailure.LINK_ERROR), UploadState.FAILED)
        }
    }

    private fun answer(reply: UploadReply) {
        responseMillis = reply.responseLatencyMillis
        when {
            reply.status == UploadReply.NO_STATUS ->
                settle(UploadResult.Failed(UploadFailure.LINK_ERROR), UploadState.FAILED)
            reply.status == HTTP_BUSY -> {
                onRefused()
                settle(UploadResult.Refused503, UploadState.DONE)
            }
            reply.status !in HTTP_OK_MIN..HTTP_OK_MAX ->
                settle(UploadResult.Failed(UploadFailure.HTTP_ERROR), UploadState.DONE)
            else -> settle(parseTranscription(reply.body, reply.responseLatencyMillis), UploadState.DONE)
        }
    }

    private companion object {
        const val OPEN_TIMEOUT_MS = 1_000L
        const val QUEUE_CAP_MS = 5_000L
        const val EARLY_REPLY_MS = 300L
        const val HTTP_BUSY = 503
        const val HTTP_OK_MIN = 200
        const val HTTP_OK_MAX = 299
    }
}

/** The Mac's early answer, or null on any failure. A cancellation is rethrown, never swallowed. */
@Suppress("TooGenericExceptionCaught", "SwallowedException")
private suspend fun earlyReply(stream: UploadStream): UploadReply? =
    try {
        stream.finish()
    } catch (cancelled: CancellationException) {
        throw cancelled
    } catch (failure: Exception) {
        null
    }

@Serializable
private class TranscriptionReply(val text: String = "", val duration: Double = 0.0)

private val TRANSCRIPTION_JSON = Json { ignoreUnknownKeys = true }

/** The Mac's `verbose_json` answer as a result. Only `text` and `duration` are read. */
@Suppress("SwallowedException")
private fun parseTranscription(
    body: String,
    responseLatencyMillis: Long?,
): UploadResult =
    try {
        val parsed = TRANSCRIPTION_JSON.decodeFromString(TranscriptionReply.serializer(), body)
        when {
            parsed.text.isBlank() -> UploadResult.Empty
            else -> UploadResult.Ok(parsed.text, parsed.duration, responseLatencyMillis)
        }
    } catch (malformed: SerializationException) {
        UploadResult.Failed(UploadFailure.BAD_RESPONSE)
    } catch (malformed: IllegalArgumentException) {
        UploadResult.Failed(UploadFailure.BAD_RESPONSE)
    }
