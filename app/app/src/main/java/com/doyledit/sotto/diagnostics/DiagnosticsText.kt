// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.diagnostics

import java.time.Instant

/**
 * The plain-text export: one line per event, `timestamp type key=value ...`. Every value is a
 * number, a boolean or an enum name, so the text carries no free text either.
 */
object DiagnosticsText {
    /**
     * Render [events] as text, one line each, in the order given.
     *
     * Arguments:
     *     events: The events to render.
     */
    fun render(events: List<DiagnosticsEvent>): String = events.joinToString(separator = "") { line(it) + "\n" }

    private fun line(event: DiagnosticsEvent): String {
        val stamp = Instant.ofEpochMilli(event.atMillis).toString().substringBefore('.').removeSuffix("Z") + "Z"
        val body =
            when (event) {
                is LinkEvent ->
                    "link plane=${event.plane} ok=${event.ok} failure=${event.failure.text()} " +
                        "http=${event.httpStatus.text()} durationMs=${event.durationMillis.text()} " +
                        "repeats=${event.repeats} network=${event.context.network} " +
                        "screenOn=${event.context.screenOn} dozing=${event.context.dozing} " +
                        "batterySaver=${event.context.batterySaver}"
                is WakeEvent ->
                    "wake kind=${event.kind} peak=${event.peakScore} threshold=${event.threshold} " +
                        "match=${event.matchScore.text()}"
                is FastPathEvent ->
                    "fastpath intent=${event.intent} outcome=${event.outcome} step=${event.step.text()} " +
                        "durationMs=${event.durationMillis}"
                is FastPathFaultEvent -> "fastpath_fault stage=${event.stage}"
                is MacUploadEvent ->
                    "mac_upload encoder=${event.encoder} reason=${event.encoderReason} bytes=${event.bytes} " +
                        "audio=${event.durationBucket} outcome=${event.outcome} setupMs=${event.setupMillis.text()} " +
                        "writeMs=${event.writeMillis.text()} responseMs=${event.responseMillis.text()} " +
                        "waitMs=${event.waitMillis.text()} chunks=${event.chunks}"
                is TurnEvent ->
                    "turn mode=${event.mode} servedBy=${event.servedBy} ok=${event.ok} " +
                        "failure=${event.failure.text()} wakeToMicOpen=${event.wakeToMicOpenMillis.text()} " +
                        "speechEndToTranscript=${event.speechEndToTranscriptMillis.text()} " +
                        "transcriptToFirstByte=${event.transcriptToFirstByteMillis.text()} " +
                        "firstByteToFirstAudio=${event.firstByteToFirstAudioMillis.text()}"
            }
        return "$stamp $body"
    }

    private fun Any?.text(): String = this?.toString() ?: "-"
}
