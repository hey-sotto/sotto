// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.tools

import android.content.Context
import android.content.pm.PackageManager
import androidx.core.content.ContextCompat
import com.doyledit.sotto.assist.AssistantRoleController
import kotlinx.coroutines.channels.BufferOverflow
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.MutableSharedFlow
import kotlinx.coroutines.flow.drop
import kotlinx.coroutines.flow.map
import kotlinx.coroutines.flow.merge

/**
 * The live [CapabilityProvider]: it reads each capability key's backing grant off the OS and
 * assembles the `caps.report` snapshot (docs/specs/tools.md sections 4.3 and 6).
 *
 * The v1 toolset is backed by four different kinds of grant, and the probe covers all four:
 *
 *  - **A runtime permission** ([CAPABILITY_PERMISSIONS]): `sms`, `phone_call`, `contacts`, and
 *    the two calendar keys. Granted when the app currently holds the matching `android.permission.*`.
 *  - **A special access**: `notifications`, granted when the user has enabled the sotto
 *    notification listener in system settings and Android has bound it.
 *  - **The Shizuku bridge**: `shizuku`, granted when the bridge is authorized. This is also the
 *    `shizuku` flag of the report, which gates every elevated tool.
 *  - **No grant gate at all** ([UNGATED_CAPABILITIES]): alarms, intents, clipboard, battery,
 *    media, and the flashlight need no permission the user can withhold, so their key is always
 *    reported. The phone's enablement policy, not a grant, is what gates those tools; an
 *    executor still reports its own [ToolOutcome.Unavailable] when the hardware is absent (a
 *    phone with no flash) or the platform refuses the call.
 *
 * `location` is the one key tools.md section 6 gives two backings, "Shizuku or
 * `ACCESS_FINE_LOCATION`", and the probe reports only the Shizuku one. The app declares no
 * location permission, and [CapabilitySnapshot.available] applies the elevated-tool Shizuku gate
 * to `set_location_mode` regardless, so reporting the key off a location grant would tell the Mac
 * the tool is callable and then have the phone veto every call. Adopting the second backing means
 * declaring the permission and narrowing that gate together; until then the honest report is that
 * this phone holds `location` only through Shizuku.
 *
 * Every seam is injected, so the mapping is exercised in plain JVM tests; [fromContext] wires the
 * on-device sources.
 *
 * Arguments:
 *     permissions: The runtime-permission source (the app's live granted permissions).
 *     notifications: The notification-listener access, read for its enablement only.
 *     shizuku: Whether the Shizuku bridge is authorized right now.
 *     holdsAssistant: Whether sotto holds the Assistant role. Google Play allows `SEND_SMS` only
 *         then, so `sms` is not reported (and the Mac stops offering `send_sms`) without it.
 */
class CapabilityProbe(
    private val permissions: RuntimePermissionState,
    private val notifications: NotificationAccess,
    private val shizuku: () -> Boolean,
    private val holdsAssistant: () -> Boolean,
) : CapabilityProvider {
    override fun snapshot(): CapabilitySnapshot {
        val shizukuGranted = shizuku()
        val textingAllowed = holdsAssistant()
        val granted =
            buildSet {
                addAll(UNGATED_CAPABILITIES)
                CAPABILITY_PERMISSIONS.forEach { (capability, permission) ->
                    val allowed = capability != Capability.SMS || textingAllowed
                    if (allowed && permissions.isGranted(permission)) add(capability)
                }
                if (notifications.isEnabled()) add(Capability.NOTIFICATIONS)
                if (shizukuGranted) {
                    add(Capability.SHIZUKU)
                    add(Capability.LOCATION)
                }
            }
        // Only calls can be asked for at the point of use; `sms` is the assistant role's alone.
        val requestable = REQUESTABLE_CAPABILITIES.filterTo(mutableSetOf()) { it !in granted }
        return CapabilitySnapshot(granted = granted, shizuku = shizukuGranted, requestable = requestable)
    }

    companion object {
        /**
         * The capability keys backed by a runtime permission the user grants in a system dialog.
         * The permission strings are the executors' own constants, so the grant the probe reports
         * and the grant the executor re-checks can never drift apart.
         */
        val CAPABILITY_PERMISSIONS: Map<String, String> =
            mapOf(
                Capability.SMS to SmsToolExecutor.SEND_SMS_PERMISSION,
                Capability.PHONE_CALL to PlaceCallToolExecutor.CALL_PHONE_PERMISSION,
                Capability.CALENDAR_READ to CalendarToolExecutor.READ_CALENDAR_PERMISSION,
                Capability.CALENDAR_WRITE to CalendarToolExecutor.WRITE_CALENDAR_PERMISSION,
                Capability.CONTACTS to RecipientResolver.READ_CONTACTS_PERMISSION,
            )

        /**
         * Capabilities requested alongside a capability's own, because the tool is better with
         * them: enabling `send_sms` or `place_call` also asks for contacts, so "text Mom" can
         * resolve a name. Declining leaves the tool working for numbers.
         */
        private val COMPANION_CAPABILITIES: Map<String, List<String>> =
            mapOf(
                Capability.SMS to listOf(Capability.CONTACTS),
                Capability.PHONE_CALL to listOf(Capability.CONTACTS),
            )

        /**
         * Capabilities whose permission the phone asks for at the point of use, so the Mac keeps
         * offering the tool while it is missing and reports it in `requestable`. `sms` is not here
         * on purpose (Play: `SEND_SMS` only through the assistant role).
         */
        val REQUESTABLE_CAPABILITIES: Set<String> = setOf(Capability.PHONE_CALL)

        /** The capability key whose runtime permission is [permission], or null. */
        fun capabilityForPermission(permission: String): String? =
            CAPABILITY_PERMISSIONS.entries.firstOrNull { it.value == permission }?.key

        /** The companion capability keys [capability] is better with, or empty. */
        fun companionCapabilities(capability: String?): List<String> = COMPANION_CAPABILITIES[capability].orEmpty()

        /**
         * The capability keys behind no OS grant (section 6): their tools use APIs any app may
         * call, so the key is always reported and the Tools-screen toggle is the only gate.
         */
        val UNGATED_CAPABILITIES: Set<String> =
            setOf(
                Capability.ALARMS,
                Capability.INTENTS,
                Capability.CLIPBOARD_READ,
                Capability.CLIPBOARD_WRITE,
                Capability.DEVICE_STATUS,
                Capability.MEDIA,
                Capability.FLASHLIGHT,
            )

        /**
         * The runtime permissions the Tools screen must request when the user enables a tool whose
         * catalog `capability` key is [capability], or empty when there is nothing to request: the
         * key is ungated, a special access (the notification listener), Shizuku, or absent. The
         * catalog names the key for every tool, so this covers tools newer than this build.
         */
        fun runtimePermissionsForCapability(capability: String?): List<String> =
            capability
                ?.let { key -> (listOf(key) + companionCapabilities(key)).mapNotNull(CAPABILITY_PERMISSIONS::get) }
                .orEmpty()

        /**
         * Build the on-device probe: the app's live permission grants, the notification listener's
         * binding, and the caller's view of the Shizuku bridge.
         *
         * Arguments:
         *     context: Any context; the application context is retained.
         *     shizuku: Whether the Shizuku bridge is authorized right now, read fresh per snapshot
         *         (the tool-loop graph passes its grant manager's live flag).
         */
        fun fromContext(
            context: Context,
            shizuku: () -> Boolean,
        ): CapabilityProbe {
            val app = context.applicationContext
            return CapabilityProbe(
                permissions = { permission ->
                    ContextCompat.checkSelfPermission(app, permission) == PackageManager.PERMISSION_GRANTED
                },
                notifications = SottoNotificationListenerService.access(app),
                shizuku = shizuku,
                holdsAssistant = { AssistantRoleController.forContext(app).holdsRole },
            )
        }
    }
}

/**
 * The phone's "a grant may have moved, re-probe" signal (docs/specs/tools.md section 4.3), the
 * [ToolAvailability.changes] the tool loop reports on. It merges the two ways a grant moves:
 *
 *  - **A poke** ([poke]), for a grant Android tells no one about: it hands a runtime-permission
 *    result to the requesting UI, and a notification-listener flip only to the bound service.
 *    Replayed, so a poke landing before the tool loop subscribes (the window while its opening
 *    `caps.report` is still going out on the socket) is delivered rather than dropped. Replaying a
 *    stale poke costs nothing: the handler re-probes, sees an unchanged snapshot, and sends nothing.
 *  - **The Shizuku grant state**, which is already observable. Its replayed current value is
 *    dropped, since the opening `caps.report` carried exactly that.
 *
 * A signal carries no payload: it says "look again", never what changed, so a spurious one is only
 * ever a wasted re-probe.
 *
 * Arguments:
 *     shizuku: The live Shizuku grant state.
 */
internal class CapabilityChangeSignal(shizuku: Flow<ShizukuGrantState>) {
    private val pokes =
        MutableSharedFlow<Unit>(replay = 1, onBufferOverflow = BufferOverflow.DROP_OLDEST)

    /** The merged signal to hand to [ToolAvailability.of]. */
    val changes: Flow<Unit> = merge(pokes, shizuku.drop(1).map { })

    /** Signal that a grant may have moved. Never suspends and never fails. */
    fun poke() {
        pokes.tryEmit(Unit)
    }
}
