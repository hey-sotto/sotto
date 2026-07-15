// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.tools

import android.content.Context
import androidx.datastore.preferences.core.PreferenceDataStoreFactory
import com.doyledit.sotto.tools.control.ControlStream
import com.doyledit.sotto.tools.control.SidecarControlStreamClient
import com.doyledit.sotto.tools.control.TunnelingToolPolicyClient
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
 * native `send_sms` executor; the remaining tools resolve to `unavailable` until their
 * executors register. The policy mirror is the DataStore-backed [ToolPolicyStore] (the
 * Tools-screen toggles), whose edits are written through to the Mac by
 * [TunnelingToolPolicyClient] when a Mac is paired. The capability snapshot still reports only
 * the live Shizuku state until the per-permission capability probe lands, so a `send_sms` call
 * is still gated `unavailable` by the empty capability snapshot until then. `caps.report` is
 * emitted on connect.
 *
 * Arguments:
 *     context: Any context; the application context is retained.
 */
class ToolLoop private constructor(context: Context) {
    private val appContext = context.applicationContext
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Default)

    private val grantManager = ShizukuGrantManager(RealShizukuBridge.getInstance(), scope)
    private val gate = ElevatedActionGate(InMemoryElevatedActionAuditLog())

    /** The confirmation prompter shared with the on-screen confirmation card. */
    val confirmation: ToolConfirmationController = ToolConfirmationController()

    /**
     * The on-device executor registry. `send_sms` is wired to the native [SmsToolExecutor]
     * (the first real device action); the remaining tools resolve to `unavailable` until their
     * sibling executors register.
     */
    val executors: DeviceToolExecutorRegistry =
        DeviceToolExecutorRegistry(
            mapOf("send_sms" to SmsToolExecutor.fromContext(appContext)),
        )

    private val elevated =
        ElevatedActionAuthorizer { tool, invocationId ->
            gate.authorize(tool, invocationId, grantManager.currentState())
        }

    /**
     * The write-through to the Mac authority (docs/specs/tools.md section 4.1). It resolves
     * the paired Mac lazily per edit, so a toggle flipped before pairing simply stays local
     * (the reconciling sync pushes it once a Mac is paired) instead of dialing a peer the
     * user never trusted.
     */
    private val policyWriteThrough =
        ToolPolicyWriteThrough { tool, enabled ->
            MacPeerStore.forContext(appContext).load()?.let { macPeer ->
                TunnelingToolPolicyClient(
                    LocalSocketConnector(SidecarHost.socketPath(appContext)),
                    macPeer,
                ).write(tool, enabled)
            }
        }

    /** The DataStore-backed Tools-screen policy mirror, shared with the Tools screen. */
    val policyStore: ToolPolicyStore =
        ToolPolicyStore(
            PreferenceDataStoreFactory.create(scope = scope) {
                File(appContext.filesDir, "tool_policy.preferences_pb")
            },
            scope,
            policyWriteThrough,
        )

    private val availability =
        ToolAvailability.of(
            // The persisted Tools-screen toggles are the phone's hard local veto.
            policy = policyStore,
            // Report only the live Shizuku state; per-permission capabilities land later.
            capabilities = { CapabilitySnapshot(granted = emptySet(), shizuku = grantManager.capabilityGranted) },
        )

    private val opener =
        sidecarControlStreamOpener(
            SidecarControlStreamClient(LocalSocketConnector(SidecarHost.socketPath(appContext))),
        ) {
            // The real paired Mac only: load() is null until the phone pairs (the dev-seed
            // fallback in effective() is not a dial target for the tool loop), so an unpaired
            // phone makes the opener throw and the controller idles on its backoff instead of
            // dialing a peer the user never trusted.
            MacPeerStore.forContext(appContext).load()?.nodeId
        }

    /** Drives the control stream to the Mac; run in the foreground service's scope. */
    val controller: ToolLoopController = ToolLoopController(opener, ::buildHandler)

    private fun buildHandler(stream: ControlStream): ToolInvocationHandler =
        ToolInvocationHandler(
            stream = stream,
            availability = availability,
            executor = executors,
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
