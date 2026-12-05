// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.tools

import android.content.Context
import androidx.datastore.preferences.core.PreferenceDataStoreFactory
import com.doyledit.sotto.assist.AssistantRoleController
import com.doyledit.sotto.diagnostics.AndroidDeviceContextSource
import com.doyledit.sotto.diagnostics.DiagnosticsLog
import com.doyledit.sotto.notify.Alerts
import com.doyledit.sotto.notify.LinkLossWatcher
import com.doyledit.sotto.sync.SyncGraph
import com.doyledit.sotto.tools.control.ControlStream
import com.doyledit.sotto.tools.control.SidecarControlStreamClient
import com.doyledit.sotto.tools.control.sidecarControlStreamOpener
import com.doyledit.sotto.transport.LocalSocketConnector
import com.doyledit.sotto.transport.MacPeerStore
import com.doyledit.sotto.transport.SidecarHost
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import java.io.File

/**
 * The process-scoped tool-loop graph (docs/specs/tools.md sections 3 and 4). It wires the
 * single [ToolInvocationHandler] the phone runs, plus the [ToolLoopController] that keeps a
 * control stream to the Mac attached, from the collaborators that already exist on device:
 * the [SidecarControlStreamClient] over the local sidecar socket, the paired Mac from
 * [MacPeerStore], the [ElevatedActionGate] fed by the live Shizuku grant, the
 * [ToolConfirmationController] confirmation bridge, and the [DeviceToolExecutorRegistry].
 *
 * A process singleton (see [getInstance]) so the foreground [com.doyledit.sotto.ToolLoopService]
 * and the confirmation UI share one [confirmation] prompter and one grant view. The Shizuku
 * bridge it holds only runs on a device, so this class carries no unit tests; the tested
 * seams are [ToolLoopController] and [DeviceToolExecutorRegistry].
 *
 * Wiring notes for the sibling tool-loop issues (#240): the executor registry now carries the
 * native executor for every non-Shizuku phone tool (`send_sms`, `place_call`, timers and
 * alarms, calendar read/write, notifications, the intent tools, clipboard, battery, media, and
 * flashlight), plus the Shizuku-backed `toggle_setting`; `app_control` and `set_location_mode`
 * remain the only unregistered tools and cleanly resolve `unavailable`. The policy mirror is
 * the DataStore-backed [ToolPolicyStore] (the Tools-screen toggles), whose edits are replicated
 * to the Mac as `tool_toggle` rows through the [SyncGraph] outbox. The capability half is
 * the live [CapabilityProbe], so an enabled tool whose grant the phone actually holds is
 * callable end to end; `caps.report` is emitted on connect and re-emitted whenever a grant moves
 * ([notifyCapabilitiesChanged] and the Shizuku grant state).
 *
 * Arguments:
 *     context: Any context; the application context is retained.
 */
class ToolLoop private constructor(context: Context) {
    private val appContext = context.applicationContext
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Default)

    private val grantManager = ShizukuGrantManager(RealShizukuBridge.getInstance(), scope)
    private val gate = ElevatedActionGate(InMemoryElevatedActionAuditLog())

    // The tool loop is the phone's background half, so it is exactly where a notification is
    // the only way to reach the user: a confirmation card nobody can see, an action that
    // failed, a link that has been down for a while (issue #301).
    private val alerts = Alerts.getInstance(appContext)

    /** The confirmation prompter shared with the on-screen confirmation card. */
    val confirmation: ToolConfirmationController = ToolConfirmationController(alerts)

    /**
     * The on-device executor registry. Every non-Shizuku phone tool is wired to its native
     * executor, and Shizuku `toggle_setting` to the [ShizukuElevatedExecutor]. `app_control` and
     * `set_location_mode` have no executor yet, so they cleanly resolve `unavailable`.
     */
    val executors: DeviceToolExecutorRegistry =
        DeviceToolExecutorRegistry(
            buildMap {
                val sms = SmsToolExecutor.fromContext(appContext)
                put("send_sms", sms)
                put("place_call", PlaceCallToolExecutor.fromContext(appContext))
                val alarms = AlarmToolExecutor.fromContext(appContext)
                put("set_timer", alarms)
                put("set_alarm", alarms)
                val calendar = CalendarToolExecutor.fromContext(appContext)
                put("calendar_read", calendar)
                put("calendar_write", calendar)
                put("read_notifications", NotificationToolExecutor(SottoNotificationListenerService.access(appContext)))
                val intents = IntentToolExecutor.fromContext(appContext)
                put("open_app", intents)
                put("start_navigation", intents)
                put("share_content", intents)
                val clipboard = ClipboardToolExecutor.fromContext(appContext)
                put("read_clipboard", clipboard)
                put("write_clipboard", clipboard)
                put("get_battery", BatteryToolExecutor.fromContext(appContext))
                put("media_control", MediaToolExecutor.fromContext(appContext))
                put("toggle_flashlight", FlashlightToolExecutor.fromContext(appContext))
                put("toggle_setting", ShizukuElevatedExecutor())
            },
        )

    // An action the user asked for and did not get is worth a notification, since the Mac's
    // wording of the failure is buried in a reply they may not be listening to (issue #301).
    private val alertingExecutors = AlertingToolExecutor(executors, alerts)

    private val elevated =
        ElevatedActionAuthorizer { tool, invocationId ->
            gate.authorize(tool, invocationId, grantManager.currentState())
        }

    /**
     * The write-through to the Mac authority (docs/specs/tools.md section 4.1). The toggle
     * becomes a replicated `tool_toggle` row in the sync outbox (sync.md section 7.4): a
     * toggle flipped before pairing, or with the Mac asleep, simply waits dirty in the
     * mirror until a session drains, instead of being shouted one way at a peer that may
     * not be there.
     */
    private val policyWriteThrough: ToolPolicyWriteThrough =
        SyncGraph.getInstance(appContext).toolPolicyWriteThrough

    /** The DataStore-backed Tools-screen policy mirror, shared with the Tools screen. */
    val policyStore: ToolPolicyStore =
        ToolPolicyStore(
            PreferenceDataStoreFactory.create(scope = scope) {
                File(appContext.filesDir, ToolPolicyStore.FILE_NAME)
            },
            scope,
            policyWriteThrough,
        )

    /**
     * The Mac's tool catalog (`GET /v1/tools`) with its on-disk copy, shared by the Tools screen
     * and the settings erase. The paired Mac is resolved per read, so a pairing completed after
     * this graph was built still takes effect.
     */
    val catalogSource: ToolCatalogSource =
        ToolCatalogSource(
            PairedToolCatalogClient(
                resolve = {
                    MacPeerStore.forContext(appContext).load()?.let { macPeer ->
                        TunnelingToolCatalogClient(LocalSocketConnector(SidecarHost.socketPath(appContext)), macPeer)
                    }
                },
            ),
            DataStoreToolCatalogCache(
                PreferenceDataStoreFactory.create(scope = scope) {
                    File(appContext.filesDir, DataStoreToolCatalogCache.FILE_NAME)
                },
            ),
        )

    /**
     * The runner the phone's own fast path uses: the handler's precheck and guarded execute over the
     * same [alertingExecutors], so a quick command and a Mac `tool.invoke` share one device path.
     */
    val localRunner: LocalToolRunner by lazy { LocalToolRunner(availability, alertingExecutors, elevated) }

    /** Whether the fast path may run a tool here (policy, confirm, capability, risk, synced toggles). */
    val fastPathGate: FastPathToolGate by lazy {
        FastPathToolGate(
            availability = availability,
            confirmOf = { tool -> policyStore.toggles.value[tool]?.confirm ?: ToolToggle.CONFIRM_DEFAULT },
            mirror = { SyncGraph.getInstance(appContext).mirror.snapshot.value },
        )
    }

    private val capabilitySignal = CapabilityChangeSignal(grantManager.grantState)

    private val capabilityProbe = CapabilityProbe.fromContext(appContext) { grantManager.capabilityGranted }

    /** The capability keys the phone holds right now, read fresh (the Tools screen's grant state). */
    fun grantedCapabilities(): Set<String> = capabilityProbe.snapshot().granted

    private val availability =
        ToolAvailability.of(
            // The persisted Tools-screen toggles are the phone's hard local veto.
            policy = policyStore,
            // The live per-permission, listener, and Shizuku grants are the capability half.
            capabilities = capabilityProbe,
            changes = capabilitySignal.changes,
        )

    /**
     * Re-probe the phone's capabilities and, if a grant moved, re-report them to the Mac
     * (docs/specs/tools.md section 4.3). Callers are the two places that learn of a grant the
     * tool loop cannot observe: the Tools screen, once a runtime-permission dialog resolves, and
     * [SottoNotificationListenerService], when Android binds or unbinds the listener.
     */
    fun notifyCapabilitiesChanged() {
        capabilitySignal.poke()
    }

    private val assistantRoleWatcher =
        AssistantRoleWatcher(AssistantRoleController.forContext(appContext)::refreshHeld, ::notifyCapabilitiesChanged)

    /**
     * Called whenever the app comes to the foreground: re-reads the Assistant role (which moves in
     * system settings, unobserved) and re-reports capabilities if it changed, so the Mac stops
     * offering `send_sms` once the role is lost.
     */
    fun onAppForeground() {
        assistantRoleWatcher.check()
    }

    private val opener =
        sidecarControlStreamOpener(
            SidecarControlStreamClient(LocalSocketConnector(SidecarHost.socketPath(appContext))),
        ) {
            // The real paired Mac only: load() is null until the phone pairs, so an unpaired
            // phone makes the opener throw and the controller idles on its backoff instead of
            // dialing a peer the user never trusted.
            MacPeerStore.forContext(appContext).load()?.nodeId
        }

    // This loop is the only part of the phone that watches the link continuously while the app
    // is backgrounded, so its dial results are what the link-loss alert is built from.
    private val linkLoss = LinkLossWatcher(alerts)

    /** Drives the control stream to the Mac; run in the foreground service's scope. */
    val controller: ToolLoopController =
        ToolLoopController(
            opener,
            ::buildHandler,
            onDialResult = linkLoss::onDialResult,
            diagnostics = DiagnosticsLog.get(appContext),
            deviceContext = AndroidDeviceContextSource(appContext),
        )

    private fun buildHandler(stream: ControlStream): ToolInvocationHandler =
        ToolInvocationHandler(
            stream = stream,
            availability = availability,
            executor = alertingExecutors,
            prompter = confirmation,
            elevated = elevated,
        )

    companion object {
        @Volatile
        private var instance: ToolLoop? = null

        /** The process-wide tool-loop graph, built on first use. */
        fun getInstance(context: Context): ToolLoop =
            instance ?: synchronized(this) {
                instance ?: ToolLoop(context).also { instance = it }
            }
    }
}
