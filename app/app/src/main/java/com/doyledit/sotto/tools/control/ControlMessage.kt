// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.tools.control

import kotlinx.serialization.SerialName
import kotlinx.serialization.Serializable
import kotlinx.serialization.SerializationException
import kotlinx.serialization.descriptors.elementNames
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonElement
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive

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
        // Optional on the wire: a Mac that predates it never sees it, a frame without it reads empty.
        val requestable: List<String> = emptyList(),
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
 *
 * Two decode paths. [decode] is strict and used by the conformance test and the client that
 * knows every frame is a known type. [decodeOrNull] is the lenient reader path: it returns
 * null for a well-formed frame whose `type` this build does not know, so the stream loop can
 * skip a future message type rather than tear the stream down. This mirrors the Mac's
 * `appctrl.py` `decode`, which parses any frame to a raw mapping and lets the reader skip an
 * unrecognized `type`. A genuinely malformed frame (not a JSON object, or no string `type`)
 * still throws on both paths, matching `appctrl.py` raising `ValueError` in those cases.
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

    /**
     * The `type` discriminator strings this build can decode, derived from the sealed
     * serializer's subtype descriptor so it can never drift from the [ControlMessage]
     * subtypes. Element 0 of the sealed descriptor is the `type` tag; element 1 is the
     * polymorphic union whose element names are the subtype [SerialName]s.
     */
    val KNOWN_TYPES: Set<String> = serializer.descriptor.getElementDescriptor(1).elementNames.toSet()

    /** Serialize one control message to its length-prefix-ready UTF-8 JSON body. */
    fun encode(message: ControlMessage): ByteArray = json.encodeToString(serializer, message).encodeToByteArray()

    /** Deserialize one control-frame body into a typed [ControlMessage]. */
    fun decode(bytes: ByteArray): ControlMessage = json.decodeFromString(serializer, bytes.decodeToString())

    /**
     * Lenient decode for the reader loop. Returns the typed message for a known `type`, or
     * null for a well-formed object whose `type` this build does not recognize (a
     * forward-compatible future frame the reader should skip). Throws [SerializationException]
     * on a real malformed frame: a body that is not a JSON object, or one with no string
     * `type`.
     *
     * Arguments:
     *     bytes: The UTF-8 JSON frame body.
     *
     * Returns:
     *     The decoded [ControlMessage], or null if the `type` is unknown and the frame should
     *     be skipped.
     */
    fun decodeOrNull(bytes: ByteArray): ControlMessage? {
        val element = json.parseToJsonElement(bytes.decodeToString())
        if (element !is JsonObject) {
            throw SerializationException("control frame is not a JSON object")
        }
        val typeElement = element["type"]
        if (typeElement !is JsonPrimitive || !typeElement.isString) {
            throw SerializationException("control frame has no string 'type'")
        }
        if (typeElement.content !in KNOWN_TYPES) return null
        return json.decodeFromJsonElement(serializer, element)
    }
}
