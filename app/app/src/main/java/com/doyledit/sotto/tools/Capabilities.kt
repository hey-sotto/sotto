// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.tools

import com.doyledit.sotto.tools.control.CTRL_PROTOCOL_VERSION
import com.doyledit.sotto.tools.control.ControlMessage

/**
 * The stable capability keys the phone reports as granted in `caps.report` (docs/specs/
 * tools.md sections 4.3 and 6). Each key is the OS-permission-or-grant a phone-side tool
 * is `backed_by`; the Mac applies `callable = policy_enabled AND capability_available`
 * against exactly these keys, so the strings are contract and must not drift.
 */
object Capability {
    const val SMS: String = "sms"
    const val NOTIFICATIONS: String = "notifications"
    const val PHONE_CALL: String = "phone_call"
    const val ALARMS: String = "alarms"
    const val CALENDAR_READ: String = "calendar_read"
    const val CALENDAR_WRITE: String = "calendar_write"
    const val INTENTS: String = "intents"
    const val CLIPBOARD_READ: String = "clipboard_read"
    const val CLIPBOARD_WRITE: String = "clipboard_write"
    const val DEVICE_STATUS: String = "device_status"
    const val MEDIA: String = "media"
    const val FLASHLIGHT: String = "flashlight"
    const val SHIZUKU: String = "shizuku"
    const val LOCATION: String = "location"

    /**
     * Contact lookup (READ_CONTACTS). Not a tool's own gate: `send_sms` and `place_call` work
     * with a number alone. It is reported so the Mac knows a contact name can be resolved here.
     */
    const val CONTACTS: String = "contacts"

    /**
     * The v1 tool `name` to `capability` key mapping (docs/specs/tools.md section 6). A tool
     * absent from this map has no phone capability gate (it is a Mac-side tool the phone
     * never receives, so it is not listed).
     */
    val TOOL_CAPABILITY: Map<String, String> =
        mapOf(
            "send_sms" to SMS,
            "read_notifications" to NOTIFICATIONS,
            "place_call" to PHONE_CALL,
            "set_timer" to ALARMS,
            "set_alarm" to ALARMS,
            "calendar_read" to CALENDAR_READ,
            "calendar_write" to CALENDAR_WRITE,
            "open_app" to INTENTS,
            "start_navigation" to INTENTS,
            "share_content" to INTENTS,
            "read_clipboard" to CLIPBOARD_READ,
            "write_clipboard" to CLIPBOARD_WRITE,
            "get_battery" to DEVICE_STATUS,
            "media_control" to MEDIA,
            "toggle_flashlight" to FLASHLIGHT,
            "toggle_setting" to SHIZUKU,
            "app_control" to SHIZUKU,
            "set_location_mode" to LOCATION,
        )

    /** The capability key a phone-side tool is gated on, or null for an unknown tool. */
    fun forTool(tool: String): String? = TOOL_CAPABILITY[tool]
}

/**
 * A snapshot of the capabilities the phone holds at the OS level right now (docs/specs/
 * tools.md section 4.3): the [granted] capability keys and whether the Shizuku bridge is
 * authorized. It is a value, computed from the live runtime permission, notification-
 * listener, and Shizuku state; the handler reports it as [ControlMessage.CapsReport] on
 * connect and on every grant change.
 *
 * Arguments:
 *     granted: The capability keys currently held (a subset of [Capability]).
 *     shizuku: Whether the Shizuku bridge is authorized (gates the Shizuku-backed tools).
 *     requestable: Capability keys not granted whose permission the phone can ask the owner for
 *         at the point of use (`phone_call`). Never `sms`, which only the assistant role grants.
 */
data class CapabilitySnapshot(
    val granted: Set<String>,
    val shizuku: Boolean,
    val requestable: Set<String> = emptySet(),
) {
    /**
     * Whether a phone-side tool's capability is available in this snapshot: its mapped
     * capability key is granted, and, for Shizuku-backed tools, the bridge is authorized.
     * This is the phone's half of the `capability_available` rule (section 2.1), applied
     * as defense in depth before the tool is executed.
     */
    fun available(tool: String): Boolean {
        val key = Capability.forTool(tool)
        val hasKey = key != null && key in granted
        return hasKey && (tool !in ElevatedActionGate.SHIZUKU_BACKED_TOOLS || shizuku)
    }

    /**
     * Whether the capability gate lets a call to [tool] through: it is [available], or its
     * capability is [requestable] so the executor can ask the owner once it has resolved the call.
     */
    fun callableOrRequestable(tool: String): Boolean {
        val key = Capability.forTool(tool)
        return available(tool) || (key != null && key in requestable)
    }

    /**
     * Render this snapshot as a `caps.report` frame (section 4.3). The granted list is
     * sorted so the frame is deterministic across reports of the same set.
     *
     * Arguments:
     *     id: The unique message id for the frame.
     *     ts: The Unix-seconds timestamp for the frame.
     */
    fun toReport(
        id: String,
        ts: Double,
    ): ControlMessage.CapsReport =
        ControlMessage.CapsReport(
            v = CTRL_PROTOCOL_VERSION,
            id = id,
            ts = ts,
            granted = granted.sorted(),
            shizuku = shizuku,
            requestable = requestable.sorted(),
        )
}

/**
 * The phone's local mirror of the Mac's enablement policy (docs/specs/tools.md section
 * 4.1). The Mac is the authority, but the phone keeps a hard local veto: it refuses to
 * execute a tool it believes is disabled, as defense in depth. The DataStore-backed
 * implementation lands with the Tools screen; the handler depends only on this seam.
 */
fun interface ToolPolicy {
    /** Whether [tool] is currently policy-enabled on this phone. */
    fun isEnabled(tool: String): Boolean
}
