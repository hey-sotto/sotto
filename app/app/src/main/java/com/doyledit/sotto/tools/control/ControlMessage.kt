// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.tools.control

import kotlinx.serialization.SerialName
import kotlinx.serialization.Serializable
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonElement

/**
 * The app-control message plane carried peer to peer over iroh (docs/specs/tools.md
 * section 3). This mirrors, field for field and wire-string for wire-string, the Rust
 * `ControlMessage` enum pinned by `sidecar/src/appctrl.rs`; the two must decode each
 * other's frames, so the discriminating `type` tag, the snake_case field names, and the
 * lowercase/snake_case enum values are all fixed by that contract, not re-derived here.
 *
 * Frames are length-prefixed JSON on the control stream ([ControlFrames]); one frame is
 * exactly one [ControlMessage]. The sidecar relays the frames verbatim, so the same
 * framing and the same JSON shape appear at both the Kotlin (phone) and Python (Mac)
 * endpoints.
 */
@Serializable
sealed interface ControlMessage {
    /** Protocol version; currently [CTRL_PROTOCOL_VERSION]. Absent decodes to 1. */
    val v: Int

    /** Unique message id (ULID recommended). */
    val id: String

    /** Unix seconds, float, when the message was produced. */
    val ts: Double

    /**
     * Dispatch a phone-side tool call (Mac to phone, section 3.3). The `arguments` are
     * already schema-validated by the orchestrator, and `requires_confirmation` is already
     * resolved from the canonical risk tier and chat policy; the phone honors it.
     */
    @Serializable
    @SerialName("tool.invoke")
    data class ToolInvoke(
        override val v: Int = CTRL_PROTOCOL_VERSION,
        override val id: String,
        @SerialName("turn_id") val turnId: String,
        override val ts: Double,
        @SerialName("invocation_id") val invocationId: String,
        val tool: String,
        val arguments: JsonElement,
        val risk: Risk,
        @SerialName("requires_confirmation") val requiresConfirmation: Boolean,
        val summary: String,
    ) : ControlMessage

    /**
     * The phone is showing a confirmation card and is waiting on the human (phone to Mac,
     * section 3.4), so the Mac can narrate and does not treat the wait as a tool timeout.
     */
    @Serializable
    @SerialName("tool.confirm_request")
    data class ToolConfirmRequest(
        override val v: Int = CTRL_PROTOCOL_VERSION,
        override val id: String,
        @SerialName("turn_id") val turnId: String,
        override val ts: Double,
        @SerialName("invocation_id") val invocationId: String,
        val prompt: String,
    ) : ControlMessage

    /**
     * The human approved or denied (phone to Mac, section 3.5). Informational and
     * auditable; the binding outcome is the following [ToolResult].
     */
    @Serializable
    @SerialName("tool.confirm_decision")
    data class ToolConfirmDecision(
        override val v: Int = CTRL_PROTOCOL_VERSION,
        override val id: String,
        @SerialName("turn_id") val turnId: String,
        override val ts: Double,
        @SerialName("invocation_id") val invocationId: String,
        val decision: Decision,
    ) : ControlMessage

    /**
     * The terminal result for one `invocation_id` (phone to Mac, section 3.6). Exactly one
     * is sent per invocation. On a non-ok status `output` and `error` stay present as JSON
     * null rather than being omitted, matching the Rust contract.
     */
    @Serializable
    @SerialName("tool.result")
    data class ToolResult(
        override val v: Int = CTRL_PROTOCOL_VERSION,
        override val id: String,
        @SerialName("turn_id") val turnId: String,
        override val ts: Double,
        @SerialName("invocation_id") val invocationId: String,
        val status: ResultStatus,
        val output: JsonElement? = null,
        val error: ToolError? = null,
    ) : ControlMessage

    /**
     * Abandon a turn (either direction, section 3.7). The receiver drops all in-flight
     * invocations for `turn_id`; a late result for a cancelled turn is ignored.
     */
    @Serializable
    @SerialName("turn.cancel")
    data class TurnCancel(
        override val v: Int = CTRL_PROTOCOL_VERSION,
        override val id: String,
        @SerialName("turn_id") val turnId: String,
        override val ts: Double,
        val reason: CancelReason,
    ) : ControlMessage

    /**
     * The phone's granted-capability snapshot (phone to Mac, section 4.3). It carries no
     * `turn_id`, rides the same control stream, and is the phone's natural first frame on
     * connect, so it is what opens the stream on the wire.
     */
    @Serializable
    @SerialName("caps.report")
    data class CapsReport(
        override val v: Int = CTRL_PROTOCOL_VERSION,
        override val id: String,
        override val ts: Double,
        val granted: List<String>,
        val shizuku: Boolean,
    ) : ControlMessage
}

/** The current control-message protocol version (docs/specs/tools.md section 3.2). */
const val CTRL_PROTOCOL_VERSION: Int = 1

/** The canonical risk tier of a tool (docs/specs/tools.md section 5). Wire: lowercase. */
@Serializable
enum class Risk {
    @SerialName("low")
    LOW,

    @SerialName("medium")
    MEDIUM,

    @SerialName("high")
    HIGH,
}

/** A human's decision on a confirmation card (section 3.5). Wire: lowercase. */
@Serializable
enum class Decision {
    @SerialName("approved")
    APPROVED,

    @SerialName("denied")
    DENIED,
}

/** The terminal status of a tool invocation (section 3.6). Wire: lowercase. */
@Serializable
enum class ResultStatus {
    @SerialName("ok")
    OK,

    @SerialName("denied")
    DENIED,

    @SerialName("error")
    ERROR,

    @SerialName("unavailable")
    UNAVAILABLE,

    @SerialName("timeout")
    TIMEOUT,
}

/** Why a turn was abandoned (section 3.7). Wire: snake_case. */
@Serializable
enum class CancelReason {
    @SerialName("barge_in")
    BARGE_IN,

    @SerialName("user_cancel")
    USER_CANCEL,

    @SerialName("timeout")
    TIMEOUT,

    @SerialName("error")
    ERROR,
}

/** The error object on a non-ok [ControlMessage.ToolResult] (section 3.6). */
@Serializable
data class ToolError(
    val code: String,
    val message: String,
)

/**
 * The single JSON codec for the control plane. `classDiscriminator = "type"` matches the
 * Rust internally-tagged enum; `encodeDefaults` keeps `v` on the wire and, with
 * `explicitNulls`, keeps a non-ok result's `output`/`error` present as null;
 * `ignoreUnknownKeys` tolerates a future field a peer adds.
 */
object ControlCodec {
    private val json: Json =
        Json {
            classDiscriminator = "type"
            encodeDefaults = true
            explicitNulls = true
            ignoreUnknownKeys = true
        }
    private val serializer = ControlMessage.serializer()

    /** Serialize one control message to its length-prefix-ready UTF-8 JSON body. */
    fun encode(message: ControlMessage): ByteArray = json.encodeToString(serializer, message).encodeToByteArray()

    /** Deserialize one control-frame body into a typed [ControlMessage]. */
    fun decode(bytes: ByteArray): ControlMessage = json.decodeFromString(serializer, bytes.decodeToString())
}
