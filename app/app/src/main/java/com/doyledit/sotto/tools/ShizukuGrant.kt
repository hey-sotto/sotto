// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.tools

/**
 * Whether the app may run Shizuku-backed elevated actions right now (docs/specs/tools.md
 * sections 4.3 and 6.2). The Shizuku-backed tools (`toggle_setting`, `app_control`, and
 * `set_location_mode`) are gated behind BOTH the policy toggle and this state being
 * [Granted]; the state also feeds the `shizuku` flag the phone reports in `caps.report`.
 *
 * [Unavailable] means no Shizuku binder is running (Shizuku not installed or not started),
 * so an elevated action is impossible. [NotGranted] means the binder is alive but the user
 * has not granted this app the Shizuku permission, so a grant must be requested explicitly.
 * [Granted] means the binder is alive and the permission is held.
 */
enum class ShizukuGrantState { Unavailable, NotGranted, Granted }

/**
 * The liveness of the Shizuku binder as observed through [ShizukuBridge]. [Absent] is no
 * running binder; [Alive] is a running binder, carrying whether this app currently holds the
 * Shizuku permission.
 */
sealed interface ShizukuBinderStatus {
    /** No Shizuku binder is reachable: Shizuku is not installed, or its service is stopped. */
    data object Absent : ShizukuBinderStatus

    /**
     * A Shizuku binder is running.
     *
     * Arguments:
     *     permissionGranted: True when this app already holds the Shizuku permission.
     */
    data class Alive(val permissionGranted: Boolean) : ShizukuBinderStatus
}

/**
 * Maps a raw [ShizukuBinderStatus] to the [ShizukuGrantState] the gate and the capability
 * report act on. Pure, so the mapping is exercised without a live binder.
 *
 * Arguments:
 *     status: The binder liveness and permission signal from the bridge.
 *
 * Returns:
 *     [ShizukuGrantState.Unavailable] when the binder is absent, [ShizukuGrantState.Granted]
 *     when it is alive and the permission is held, and [ShizukuGrantState.NotGranted]
 *     otherwise.
 */
fun shizukuGrantState(status: ShizukuBinderStatus): ShizukuGrantState =
    when (status) {
        ShizukuBinderStatus.Absent -> ShizukuGrantState.Unavailable
        is ShizukuBinderStatus.Alive ->
            if (status.permissionGranted) ShizukuGrantState.Granted else ShizukuGrantState.NotGranted
    }
