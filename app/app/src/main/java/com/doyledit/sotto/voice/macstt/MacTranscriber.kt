// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.voice.macstt

import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Deferred
import kotlinx.coroutines.async
import kotlinx.coroutines.withTimeoutOrNull
import java.util.concurrent.atomic.AtomicBoolean

/**
 * What one capture's Mac transcription came to, for the merge and the content-free log.
 *
 * Arguments:
 *     outcome: Which `mac_stt` word applies.
 *     text: The Mac's text, only for [MacSttOutcome.OK]. Never logged.
 *     waitMillis: How long the phone waited after closing the body, when it waited.
 *     responseMillis: The Mac's own response latency for the upload, when known.
 */
class MacSttReport(
    val outcome: MacSttOutcome,
    val text: String? = null,
    val waitMillis: Long? = null,
    val responseMillis: Long? = null,
)

/** One capture's seam to the Mac. Frames go in as the zipformer gets them; the answer comes out once. */
interface MacCapture {
    /** Feed one mic frame (16 kHz mono floats). Never blocks. */
    fun offer(samples: FloatArray)

    /** The speaker stopped (endpoint or push to talk release): close the body and start the wait. */
    fun endOfSpeech()

    /** The report once the Mac answered, the wait expired or the capture was cancelled; null with no Mac. */
    suspend fun await(): MacSttReport?

    /** Drop the upload. The Mac discards its buffer; nothing is published. Safe to call more than once. */
    fun cancel()

    companion object {
        /** A capture that never uses the Mac and reports nothing. */
        val None: MacCapture =
            object : MacCapture {
                override fun offer(samples: FloatArray) = Unit

                override fun endOfSpeech() = Unit

                override suspend fun await(): MacSttReport? = null

                override fun cancel() = Unit
            }
    }
}

/** Starts a [MacCapture] at each capture start. */
fun interface MacTranscriber {
    /** The capture for [kind]. A confirmation never uses the Mac. */
    fun begin(kind: UploadCaptureKind): MacCapture

    companion object {
        /** Never uses the Mac. */
        val None: MacTranscriber = MacTranscriber { MacCapture.None }
    }
}

/**
 * The production [MacTranscriber]: policy, link and uploader gates in front of one
 * [MacAudioUpload] per capture (`docs/specs/audio.md` section 12).
 *
 * Order of the gates: a confirmation (nothing), the policy ([MacSttOutcome.SKIPPED_DISABLED]),
 * the cached link status (skipped RTT or unavailable), then the uploader, which says no for 30 s
 * after a `503` ([MacSttOutcome.REFUSED]).
 *
 * Arguments:
 *     policy: Whether the phone may upload at all.
 *     link: The cached health probe.
 *     uploader: Opens the per-capture uploads and remembers a refusal.
 *     newEncoder: A fresh encoder per capture.
 *     scope: Runs the wait. Never the audio thread.
 *     clock: Monotonic milliseconds.
 */
class UploadingMacTranscriber(
    private val policy: MacTranscriptionPolicy,
    private val link: MacLinkStatus,
    private val uploader: MacAudioUploader,
    private val newEncoder: () -> MacUploadEncoder,
    private val scope: CoroutineScope,
    private val clock: () -> Long,
) : MacTranscriber {
    override fun begin(kind: UploadCaptureKind): MacCapture {
        if (kind == UploadCaptureKind.CONFIRMATION) return MacCapture.None
        val skip = if (policy.enabled()) link.gate() else MacSttOutcome.SKIPPED_DISABLED
        return if (skip != null) Skipped(skip) else open(kind)
    }

    private fun open(kind: UploadCaptureKind): MacCapture {
        val encoder = newEncoder()
        val upload = uploader.begin(encoder.contentType, kind)
        if (upload != null) return ActiveCapture(upload, encoder)
        encoder.release()
        return Skipped(MacSttOutcome.REFUSED)
    }

    private class Skipped(private val outcome: MacSttOutcome) : MacCapture {
        override fun offer(samples: FloatArray) = Unit

        override fun endOfSpeech() = Unit

        override suspend fun await(): MacSttReport = MacSttReport(outcome)

        override fun cancel() = Unit
    }

    private inner class ActiveCapture(
        private val upload: MacAudioUpload,
        private val encoder: MacUploadEncoder,
    ) : MacCapture {
        private val ended = AtomicBoolean(false)
        private val cancelled = AtomicBoolean(false)
        private val released = AtomicBoolean(false)
        private var samplesSeen = 0L
        private var unaccountedMillis = 0L

        @Volatile private var answer: Deferred<MacSttReport>? = null

        override fun offer(samples: FloatArray) {
            if (ended.get() || cancelled.get()) return
            samplesSeen += samples.size
            unaccountedMillis += samples.size * MS_PER_SECOND / SAMPLE_RATE
            runCatching { send(encoder.encode(samples)) }
        }

        private fun send(chunks: List<ByteArray>) {
            for (chunk in chunks) {
                upload.offer(chunk, unaccountedMillis)
                unaccountedMillis = 0
            }
        }

        override fun endOfSpeech() {
            if (cancelled.get() || !ended.compareAndSet(false, true)) return
            answer = scope.async { finish() }
        }

        private suspend fun finish(): MacSttReport {
            runCatching { send(encoder.finish()) }
            release()
            val timeout = MacTimeout.millis(samplesSeen.toDouble() / SAMPLE_RATE, link.workingRttMillis())
            val started = clock()
            val result = withTimeoutOrNull(timeout) { upload.close() }
            val waited = clock() - started
            if (result == null) {
                upload.cancel()
                return MacSttReport(MacSttOutcome.TIMEOUT, waitMillis = waited)
            }
            return report(result, waited)
        }

        private fun report(
            result: UploadResult,
            waited: Long,
        ): MacSttReport =
            when (result) {
                is UploadResult.Ok ->
                    if (result.text.isBlank()) {
                        MacSttReport(
                            MacSttOutcome.EMPTY,
                            waitMillis = waited,
                            responseMillis = result.responseLatencyMillis,
                        )
                    } else {
                        MacSttReport(MacSttOutcome.OK, result.text, waited, result.responseLatencyMillis)
                    }
                UploadResult.Empty -> MacSttReport(MacSttOutcome.EMPTY, waitMillis = waited)
                is UploadResult.Failed -> MacSttReport(MacSttOutcome.FAILED, waitMillis = waited)
                UploadResult.Refused503 -> MacSttReport(MacSttOutcome.REFUSED, waitMillis = waited)
                UploadResult.Cancelled -> MacSttReport(MacSttOutcome.CANCELLED, waitMillis = waited)
            }

        override suspend fun await(): MacSttReport {
            if (cancelled.get()) return MacSttReport(MacSttOutcome.CANCELLED)
            return answer?.await() ?: MacSttReport(MacSttOutcome.CANCELLED).also { cancel() }
        }

        override fun cancel() {
            if (!cancelled.compareAndSet(false, true)) return
            upload.cancel()
            release()
        }

        private fun release() {
            if (released.compareAndSet(false, true)) runCatching { encoder.release() }
        }
    }

    private companion object {
        const val SAMPLE_RATE = 16_000L
        const val MS_PER_SECOND = 1_000L
    }
}
