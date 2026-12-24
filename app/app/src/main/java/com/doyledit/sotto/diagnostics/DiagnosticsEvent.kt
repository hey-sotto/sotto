// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.diagnostics

import com.doyledit.sotto.voice.macstt.EncoderReason
import com.doyledit.sotto.voice.macstt.MacSttOutcome
import com.doyledit.sotto.voice.macstt.UploadCodec
import com.doyledit.sotto.voice.macstt.UploadOutcome
import kotlinx.serialization.SerialName
import kotlinx.serialization.Serializable

/**
 * One entry in the phone's local diagnostics log (issue #464).
 *
 * The schema is closed on purpose: every property is a number, a boolean, a fixed enum or the
 * [DeviceContext]. No property carries free text, so an exception message, a URL, a contact name
 * or a transcript cannot reach the log. `DiagnosticsSchemaTest` fails the build if a String
 * property is added. Never add a chat id, turn id, project id, the Mac's address or node id.
 */
@Serializable
sealed interface DiagnosticsEvent {
    /** Wall-clock time of the event, epoch milliseconds. */
    val atMillis: Long
}

/** The kind of link a [LinkEvent] describes. */
enum class LinkPlane { PROBE, DATA, CONTROL, SYNC }

/** Why a link or turn failed, as a fixed class. Never the exception's message. */
enum class LinkFailure { TIMEOUT, REFUSED, SIDECAR_DOWN, NOT_PAIRED, HTTP_STATUS, DROPPED, OTHER }

/** What a [WakeEvent] records about one wake attempt. */
enum class WakeKind { ACCEPTED, NEAR_MISS, VOICE_MATCH_REJECTED }

/** How a turn began. */
enum class TurnMode { VOICE_OVERLAY, VOICE_APP, TYPED }

/** Which model answered a turn. */
enum class ServedBy { MAC, ON_DEVICE }

/** The kind of network the phone was on. */
enum class NetworkKind { WIFI, CELLULAR, NONE, OTHER }

/** The phone state around a link event, which usually explains a drop (doze, saver, no Wi-Fi). */
@Serializable
data class DeviceContext(
    val network: NetworkKind,
    val screenOn: Boolean,
    val dozing: Boolean,
    val batterySaver: Boolean,
)

/**
 * A dial, probe or stream on one plane. [repeats] counts identical consecutive failures folded
 * into this one event, so a days-long outage is one line, not thousands.
 */
@Serializable
@SerialName("link")
data class LinkEvent(
    override val atMillis: Long,
    val plane: LinkPlane,
    val ok: Boolean,
    val failure: LinkFailure?,
    val httpStatus: Int?,
    val durationMillis: Long?,
    val repeats: Int,
    val context: DeviceContext,
) : DiagnosticsEvent

/** One wake-word decision: the score that fired, nearly fired, or was rejected by the voice match. */
@Serializable
@SerialName("wake")
data class WakeEvent(
    override val atMillis: Long,
    val kind: WakeKind,
    val peakScore: Float,
    val threshold: Float,
    val matchScore: Float?,
) : DiagnosticsEvent

/** One turn's stage timings. A stage the turn never reached is null, not zero. */
@Serializable
@SerialName("turn")
data class TurnEvent(
    override val atMillis: Long,
    val mode: TurnMode,
    val servedBy: ServedBy,
    val ok: Boolean,
    val failure: LinkFailure?,
    val wakeToMicOpenMillis: Long?,
    val speechEndToTranscriptMillis: Long?,
    val transcriptToFirstByteMillis: Long?,
    val firstByteToFirstAudioMillis: Long?,
    /** Whether the Mac's transcript was used, or why not: one fixed word. Null when no Mac was in play. */
    @SerialName("mac_stt") val macStt: MacSttOutcome? = null,
    /** How long the phone waited for the Mac after the body closed, milliseconds. */
    val macSttWaitMillis: Long? = null,
    /** The Mac's own response latency for the upload, milliseconds. */
    val macSttResponseMillis: Long? = null,
) : DiagnosticsEvent

/** The phone-handled request a [FastPathEvent] is about. Never the words the owner said. */
enum class FastPathIntent { TIMER, ALARM, FLASHLIGHT, BATTERY, PLAY, PAUSE, STOP, NEXT, PREVIOUS, TIME }

/** How a matched request ended: answered here, attempted and failed here, or sent on to the Mac. */
enum class FastPathOutcome { HANDLED, FAILED, DECLINED }

/** The precondition that sent a matched request to the Mac, by name only. */
enum class FastPathStep {
    PAIRED,
    BUSY,
    PROJECT,
    TOOL_OFF,
    CONFIRM_ALWAYS,
    CAPABILITY,
    HIGH_RISK,
    SYNCED_TOGGLE,
    NOT_READY,

    /** A contact name shared a word with the request (name only, never the word or the name). */
    CONTACT,
}

/**
 * One matched spoken request and what the phone did with it. A request the matcher did not
 * recognise writes nothing. [step] is set only for a declined request; [durationMillis] runs from
 * the match to the decision or the reply.
 */
@Serializable
@SerialName("fastpath")
data class FastPathEvent(
    override val atMillis: Long,
    val intent: FastPathIntent,
    val outcome: FastPathOutcome,
    val step: FastPathStep?,
    val durationMillis: Long,
) : DiagnosticsEvent

/** Where the phone's quick commands broke, by stage only. */
enum class FastPathFaultStage { MATCHER, MATCH, CONTACTS, REPLIES }

/**
 * The fast path could not run at all, so the turn went to the Mac. Written when the matcher cannot
 * be built, a match call throws, the contact read throws or the replies cannot be built. It names
 * the stage only, never the exception's message or the transcript, so a regression like a regex flag Android rejects is
 * visible on the Diagnostics screen instead of silent.
 */
@Serializable
@SerialName("fastpath_fault")
data class FastPathFaultEvent(
    override val atMillis: Long,
    val stage: FastPathFaultStage,
) : DiagnosticsEvent

/** How long the uploaded speech was, in four buckets. Never the exact length. */
enum class DurationBucket {
    UNDER_1_S,
    FROM_1_TO_3_S,
    FROM_3_TO_10_S,
    OVER_10_S,
    ;

    companion object {
        /** The bucket for [millis] of audio. */
        fun of(millis: Long): DurationBucket =
            when {
                millis < ONE_S -> UNDER_1_S
                millis < THREE_S -> FROM_1_TO_3_S
                millis < TEN_S -> FROM_3_TO_10_S
                else -> OVER_10_S
            }

        private const val ONE_S = 1_000L
        private const val THREE_S = 3_000L
        private const val TEN_S = 10_000L
    }
}

/**
 * One upload of speech to the Mac, written when the upload settles. Numbers and enums only: no
 * audio, no transcript, no address. A stage the upload never reached is null, not zero.
 *
 * [setupMillis] is dial and open. [writeMillis] runs from the first write to the end of the body.
 * [responseMillis] is the Mac's own response latency. [waitMillis] runs from the end of the body to
 * the answer.
 */
@Serializable
@SerialName("mac_upload")
data class MacUploadEvent(
    override val atMillis: Long,
    val encoder: UploadCodec,
    val encoderReason: EncoderReason,
    val bytes: Long,
    val durationBucket: DurationBucket,
    val outcome: UploadOutcome,
    val setupMillis: Long?,
    val writeMillis: Long?,
    val responseMillis: Long?,
    val waitMillis: Long?,
    val chunks: Int,
) : DiagnosticsEvent
