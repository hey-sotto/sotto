// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.diagnostics

import com.doyledit.sotto.voice.macstt.EncoderReason
import com.doyledit.sotto.voice.macstt.UploadOutcome
import java.util.Locale

/**
 * Plain words for the log's fixed enums and numbers, shared by the screen's visible text and the
 * TalkBack phrases so the two never drift. Pure functions over plain values.
 */
@Suppress("TooManyFunctions") // one lookup per fixed enum plus the event describers
object DiagnosticsWords {
    /** The first turn stage is the mic open delay, not wake-to-mic: the overlay stamps WAKE later. */
    const val MIC_OPEN_DELAY = "Mic open delay"
    const val SPEECH_END_TO_TRANSCRIPT = "Speech end to transcript"
    const val TRANSCRIPT_TO_FIRST_REPLY = "Transcript to first reply"
    const val FIRST_REPLY_TO_FIRST_AUDIO = "First reply to first audio"

    /** The statement under the on/off switch. */
    const val STAYS_ON_PHONE = "Stays on this phone. No audio, no words you said, no contact names or phone numbers."

    /** A failure class in words a person can act on. */
    fun failure(failure: LinkFailure): String =
        when (failure) {
            LinkFailure.TIMEOUT -> "timed out"
            LinkFailure.REFUSED -> "refused"
            LinkFailure.SIDECAR_DOWN -> "the phone's link service faulted"
            LinkFailure.NOT_PAIRED -> "not paired"
            LinkFailure.HTTP_STATUS -> "the Mac answered with an error"
            LinkFailure.DROPPED -> "the connection dropped"
            LinkFailure.OTHER -> "unknown fault"
        }

    /** The link a [LinkEvent] describes, as a name. */
    fun plane(plane: LinkPlane): String =
        when (plane) {
            LinkPlane.PROBE -> "Health check"
            LinkPlane.DATA -> "Chat"
            LinkPlane.CONTROL -> "Tools"
            LinkPlane.SYNC -> "Sync"
        }

    /** The phone's network, as a name. */
    fun network(network: NetworkKind): String =
        when (network) {
            NetworkKind.WIFI -> "Wi-Fi"
            NetworkKind.CELLULAR -> "cellular"
            NetworkKind.NONE -> "no network"
            NetworkKind.OTHER -> "other network"
        }

    /** The phone state around a link event: network, then only the flags that are set. */
    fun context(context: DeviceContext): String =
        buildList {
            add(network(context.network))
            add(if (context.screenOn) "screen on" else "screen off")
            if (context.dozing) add("dozing")
            if (context.batterySaver) add("battery saver on")
        }.joinToString(", ")

    /** The wake decision, as a name. */
    fun wakeKind(kind: WakeKind): String =
        when (kind) {
            WakeKind.ACCEPTED -> "Wake accepted"
            WakeKind.NEAR_MISS -> "Wake near miss"
            WakeKind.VOICE_MATCH_REJECTED -> "Wake rejected by voice match"
        }

    /** How a turn began, as a phrase. */
    fun turnMode(mode: TurnMode): String =
        when (mode) {
            TurnMode.VOICE_OVERLAY -> "Voice turn from the overlay"
            TurnMode.VOICE_APP -> "Voice turn in the app"
            TurnMode.TYPED -> "Typed turn"
        }

    /** Who answered a turn, as a phrase. */
    fun servedBy(servedBy: ServedBy): String =
        when (servedBy) {
            ServedBy.MAC -> "answered by your Mac"
            ServedBy.ON_DEVICE -> "answered on this phone"
        }

    /**
     * One event as plain sentences, with no time. The row on screen and the TalkBack phrase are
     * the same text; only the units differ ("ms" and "%" on screen, whole words spoken).
     *
     * Arguments:
     *     event: The event to describe.
     *     spoken: True for the TalkBack form.
     */
    fun describe(
        event: DiagnosticsEvent,
        spoken: Boolean,
    ): String =
        when (event) {
            is LinkEvent -> describeLink(event, spoken)
            is WakeEvent -> describeWake(event, spoken)
            is TurnEvent -> describeTurn(event, spoken)
            is FastPathEvent -> describeFastPath(event, spoken)
            is FastPathFaultEvent -> "Quick commands failed to run (${event.stage.name.lowercase()})."
            is MacUploadEvent -> describeMacUpload(event, spoken)
        }

    private fun describeMacUpload(
        event: MacUploadEvent,
        spoken: Boolean,
    ): String {
        val head =
            "Speech sent to your Mac as ${event.encoder.label}${reasonText(event.encoderReason)}, " +
                "${audioLength(event.durationBucket)} of audio, ${kilobytes(event.bytes)}: " +
                "${uploadOutcome(event.outcome)}."
        val stages =
            listOf(
                "Set-up" to event.setupMillis,
                "Sending" to event.writeMillis,
                "The Mac took" to event.responseMillis,
                "Waited" to event.waitMillis,
            ).mapNotNull { (label, millis) -> millis?.let { "$label ${time(it, spoken)}." } }
        return (listOf(head) + stages).joinToString(" ")
    }

    private fun reasonText(reason: EncoderReason): String =
        when (reason) {
            EncoderReason.OK -> ""
            EncoderReason.SETTING -> " (set in Settings)"
            EncoderReason.NO_ENCODER -> " (no opus encoder on this phone)"
            EncoderReason.SELF_TEST_FAILED -> " (the opus self test failed)"
            EncoderReason.ENCODER_FAILED -> " (the opus encoder failed earlier)"
            EncoderReason.PROBING -> " (opus was still being checked)"
        }

    private fun audioLength(bucket: DurationBucket): String =
        when (bucket) {
            DurationBucket.UNDER_1_S -> "under 1 second"
            DurationBucket.FROM_1_TO_3_S -> "1 to 3 seconds"
            DurationBucket.FROM_3_TO_10_S -> "3 to 10 seconds"
            DurationBucket.OVER_10_S -> "over 10 seconds"
        }

    private fun uploadOutcome(outcome: UploadOutcome): String =
        when (outcome) {
            UploadOutcome.OK -> "the Mac returned text"
            UploadOutcome.EMPTY -> "the Mac heard nothing to write down"
            UploadOutcome.REFUSED_503 -> "the Mac was busy"
            UploadOutcome.CANCELLED -> "cancelled"
            UploadOutcome.FAILED_OPEN_TIMEOUT -> "the link was not open in time"
            UploadOutcome.FAILED_QUEUE_OVERFLOW -> "too much audio was waiting"
            UploadOutcome.FAILED_LINK_ERROR -> "the link failed"
            UploadOutcome.FAILED_HTTP_ERROR -> "the Mac answered with an error"
            UploadOutcome.FAILED_BAD_RESPONSE -> "the Mac's answer was not readable"
            UploadOutcome.FAILED_ENCODER_ERROR -> "the encoder failed"
        }

    private fun kilobytes(bytes: Long): String {
        if (bytes < BYTES_PER_KB) return "$bytes bytes"
        return "${bytes / BYTES_PER_KB} KB"
    }

    private fun describeFastPath(
        event: FastPathEvent,
        spoken: Boolean,
    ): String {
        val what = event.intent.name.lowercase()
        val took = time(event.durationMillis, spoken)
        return when (event.outcome) {
            FastPathOutcome.HANDLED -> "Quick command $what handled on this phone in $took."
            FastPathOutcome.FAILED -> "Quick command $what failed on this phone after $took."
            FastPathOutcome.DECLINED ->
                "Quick command $what went to your Mac (${stepWords(event.step)})."
        }
    }

    private fun stepWords(step: FastPathStep?): String =
        when (step) {
            FastPathStep.CONTACT -> "a contact name matched"
            else -> step.toString().lowercase().replace('_', ' ')
        }

    private fun describeLink(
        event: LinkEvent,
        spoken: Boolean,
    ): String {
        val name = "${plane(event.plane)} link"
        val head =
            if (event.ok) {
                "$name ok"
            } else {
                buildList {
                    add("$name failed")
                    event.failure?.let { add(failure(it)) }
                    event.httpStatus?.let { add("status $it") }
                    if (event.failure == LinkFailure.DROPPED) {
                        event.durationMillis?.let { add("after ${time(it, spoken)}") }
                    }
                    if (event.repeats > 1) add("${event.repeats} times")
                }.joinToString(", ")
            }
        return "$head. ${context(event.context).replaceFirstChar { it.uppercase() }}."
    }

    private fun describeWake(
        event: WakeEvent,
        spoken: Boolean,
    ): String =
        buildList {
            add(wakeKind(event.kind))
            add("score ${percentText(event.peakScore, spoken)}")
            add("needed ${percentText(event.threshold, spoken)}")
            event.matchScore?.let { add("voice match ${percentText(it, spoken)}") }
        }.joinToString(", ") + "."

    private fun describeTurn(
        event: TurnEvent,
        spoken: Boolean,
    ): String {
        val head =
            buildList {
                add(turnMode(event.mode))
                add(servedBy(event.servedBy))
                if (!event.ok) add("did not finish")
                event.failure?.let { add(failure(it)) }
            }.joinToString(", ") + "."
        val stages =
            listOf(
                MIC_OPEN_DELAY to event.wakeToMicOpenMillis,
                SPEECH_END_TO_TRANSCRIPT to event.speechEndToTranscriptMillis,
                TRANSCRIPT_TO_FIRST_REPLY to event.transcriptToFirstByteMillis,
                FIRST_REPLY_TO_FIRST_AUDIO to event.firstByteToFirstAudioMillis,
            ).mapNotNull { (label, millis) -> millis?.let { "$label ${time(it, spoken)}." } }
        return (listOf(head) + stages).joinToString(" ")
    }

    private fun percentText(
        score: Float,
        spoken: Boolean,
    ): String = if (spoken) "${percent(score)} percent" else "${percent(score)}%"

    /** A duration in the screen's or the reader's units. */
    fun time(
        millis: Long,
        spoken: Boolean,
    ): String = if (spoken) spokenDuration(millis) else duration(millis)

    /** The footer under a capped list: how many events are kept but not drawn. */
    fun olderNotShown(count: Int): String =
        (if (count == 1) "1 older event is not shown." else "$count older events are not shown.") +
            " Export as text includes everything."

    /** A score from 0 to 1 as a whole percent. */
    fun percent(score: Float): Int = Math.round(score * PERCENT)

    /** A duration for the eye: "850 ms", "1.2 s". */
    fun duration(millis: Long): String = if (millis < MILLIS_PER_SECOND) "$millis ms" else "${seconds(millis)} s"

    /** A duration for the ear: "850 milliseconds", "1.2 seconds". */
    fun spokenDuration(millis: Long): String =
        when {
            millis < MILLIS_PER_SECOND -> "$millis milliseconds"
            else -> seconds(millis).let { if (it == "1") "1 second" else "$it seconds" }
        }

    private fun seconds(millis: Long): String {
        val tenths = Math.round(millis / TENTH_DIVISOR.toDouble())
        return if (tenths % TENTHS == 0L) {
            (tenths / TENTHS).toString()
        } else {
            String.format(Locale.ROOT, "%.1f", tenths / TENTHS.toDouble())
        }
    }

    private const val PERCENT = 100f
    private const val BYTES_PER_KB = 1_000L
    private const val MILLIS_PER_SECOND = 1_000L
    private const val TENTH_DIVISOR = 100
    private const val TENTHS = 10L
}
