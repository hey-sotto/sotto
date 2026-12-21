// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.voice.macstt

import com.doyledit.sotto.voice.bias.TranscriptNameCorrector.NameSlot
import kotlinx.coroutines.CancellationException

/**
 * What a capture publishes after the Mac had its say.
 *
 * Arguments:
 *     rawFull: The raw text the fast path reads, name-corrected.
 *     finalText: The text for the model and the composer.
 *     report: The content-free outcome, or null when the Mac was never in play (a confirmation).
 */
class MacResolution(val rawFull: String?, val finalText: String?, val report: MacSttReport?)

/**
 * One capture's path through the Mac seam, driven by `OnDeviceDictation`: begin at capture start,
 * [offer] every mic frame, [endOfSpeech] at the endpoint, then [resolve] against the phone's own
 * text. Pure Kotlin, so the whole path is tested on the JVM.
 *
 * Arguments:
 *     transcriber: Where the capture's upload comes from.
 *     contactBias: The engine's flag for this capture. False means a spoken yes or no, which is a
 *         [UploadCaptureKind.CONFIRMATION] and never reaches the Mac.
 */
class MacDictationFlow(
    transcriber: MacTranscriber,
    contactBias: Boolean,
) {
    private val capture: MacCapture = transcriber.begin(kindFor(contactBias))

    /** Feed one mic frame. Never throws, never blocks. */
    fun offer(samples: FloatArray) {
        runCatching { capture.offer(samples) }
    }

    /** The speaker stopped: close the body and start the wait. */
    fun endOfSpeech() {
        runCatching { capture.endOfSpeech() }
    }

    /** Drop the upload. Idempotent; called for every capture however it ends. */
    fun cancel() {
        runCatching { capture.cancel() }
    }

    /**
     * Wait for the Mac (under the timeout rule) and merge its text with the phone's.
     *
     * Arguments:
     *     phoneRaw: The phone's name-corrected raw text, or null.
     *     phoneFinal: Builds the phone's punctuated text. Not called when the Mac's text is used, so
     *         the phone's punctuation and truecasing are skipped for that capture.
     *     correct: This capture's name correction.
     *     nameSlot: This capture's name slot reader, for the name splice (see [MacTextMerge]).
     */
    suspend fun resolve(
        phoneRaw: String?,
        phoneFinal: () -> String?,
        correct: (String) -> String,
        nameSlot: (String) -> NameSlot? = { null },
    ): MacResolution {
        val report = runCatching { capture.await() }.getOrElse { if (it is CancellationException) throw it else null }
        val macText = report?.takeIf { it.outcome == MacSttOutcome.OK }?.text
        val merged = MacTextMerge.merge(macText, phoneRaw, null, correct, nameSlot)
        val text = if (merged.usedMac) merged else MacTextMerge.Merged(phoneRaw, phoneFinal(), usedMac = false)
        val settled =
            if (report != null && macText != null && !merged.usedMac) {
                MacSttReport(MacSttOutcome.FAILED, null, report.waitMillis, report.responseMillis)
            } else {
                report
            }
        return MacResolution(text.rawFull, text.finalText, settled)
    }

    companion object {
        /** Dictation and spoken requests may use the Mac; a yes or no never does. */
        fun kindFor(contactBias: Boolean): UploadCaptureKind =
            if (contactBias) UploadCaptureKind.DICTATION else UploadCaptureKind.CONFIRMATION
    }
}
