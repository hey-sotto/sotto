// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.tools

import android.content.Context
import com.doyledit.sotto.tools.control.ControlStream
import com.doyledit.sotto.tools.control.SidecarControlStreamClient
import com.doyledit.sotto.tools.control.sidecarControlStreamOpener
import com.doyledit.sotto.transport.LocalSocketConnector
import com.doyledit.sotto.transport.MacPeerStore
import com.doyledit.sotto.transport.SidecarHost
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob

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
 * executors register. The policy mirror is fail-closed and the capability snapshot reports
 * only the live Shizuku state until the Tools-screen policy store and the per-permission
 * capability probe land, so a `send_sms` call is still gated `unavailable` by the empty
 * capability snapshot until that probe lands. `caps.report` is already emitted on connect.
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

    private val availability =
        ToolAvailability.of(
            // Fail closed until the Tools-screen policy store is wired: refuse every tool.
            policy = { false },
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
