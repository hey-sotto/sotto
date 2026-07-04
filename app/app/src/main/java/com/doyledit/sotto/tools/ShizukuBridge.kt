// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.tools

import kotlinx.coroutines.flow.StateFlow

/**
 * The seam over the Shizuku client binder (docs/specs/tools.md section 6.2). Shizuku grants
 * the app elevated, no-root capabilities by proxying privileged calls through a user-started
 * service; this interface exposes only what the grant model needs: the live binder status
 * and an explicit permission request.
 *
 * Callers depend on this interface, never on `rikka.shizuku.Shizuku` directly, so the grant
 * lifecycle ([ShizukuGrantManager]), the gate ([ElevatedActionGate]), and the capability
 * report are all exercised in plain JVM unit tests with a fake bridge. The binder-backed
 * implementation that talks to the real Shizuku service can only run on a device with
 * Shizuku installed, so it lands with the on-device (`test:hardware`) wiring, mirroring how
 * the transport and chat backends shipped a stub ahead of the real socket.
 */
interface ShizukuBridge {
    /**
     * The current binder liveness and permission signal, updated as Shizuku starts, stops,
     * or the user changes the grant. Seeds [ShizukuGrantManager].
     */
    val binderStatus: StateFlow<ShizukuBinderStatus>

    /**
     * Asks the user to grant this app the Shizuku permission, suspending until the request
     * resolves. This is the only path to a grant: SOTTO never assumes elevated access, so a
     * grant is always the result of an explicit, user-driven request (design section 12,
     * "off by default"). Implementations treat a call while the binder is
     * [ShizukuBinderStatus.Absent] as a no-op, since there is nothing to request against.
     *
     * Returns:
     *     True when the app holds the Shizuku permission after the request, false otherwise.
     */
    suspend fun requestPermission(): Boolean
}
