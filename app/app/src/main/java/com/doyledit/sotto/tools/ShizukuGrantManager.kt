// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.tools

import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.flow.SharingStarted
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.map
import kotlinx.coroutines.flow.stateIn

/**
 * Owns the [ShizukuGrantState] the rest of the app reads, deriving it from a [ShizukuBridge]
 * and exposing the single explicit path to a grant (docs/specs/tools.md sections 4.3, 6.2).
 *
 * The manager answers "may we run an elevated action, and is Shizuku a granted capability for
 * `caps.report`?" It never widens access on its own: [requestGrant] is the only way the state
 * moves toward [ShizukuGrantState.Granted], and only the user, in the Shizuku prompt, actually
 * grants it.
 *
 * [grantState] is the observable projection for the UI; [currentState] reads the bridge
 * synchronously so callers that act on a grant do not have to wait for the flow to settle.
 *
 * Arguments:
 *     bridge: The seam over the Shizuku client binder.
 *     scope: The scope [grantState] shares in; a ViewModel scope in the app, a test scope in
 *         unit tests.
 */
class ShizukuGrantManager(
    private val bridge: ShizukuBridge,
    scope: CoroutineScope,
) {
    /** The live grant state, mapped from the bridge's binder status, for UI observation. */
    val grantState: StateFlow<ShizukuGrantState> =
        bridge.binderStatus
            .map(::shizukuGrantState)
            .stateIn(scope, SharingStarted.Eagerly, shizukuGrantState(bridge.binderStatus.value))

    /** True only when Shizuku is a granted capability, the `shizuku` flag in `caps.report`. */
    val capabilityGranted: Boolean
        get() = currentState() == ShizukuGrantState.Granted

    /** The grant state as of right now, read straight from the bridge. */
    fun currentState(): ShizukuGrantState = shizukuGrantState(bridge.binderStatus.value)

    /**
     * Requests the Shizuku grant explicitly, the only path that can move the state to
     * [ShizukuGrantState.Granted]. When Shizuku is [ShizukuGrantState.Unavailable] there is
     * nothing to prompt against, so this is a no-op that leaves the state unchanged.
     *
     * Returns:
     *     The [currentState] after the request resolves.
     */
    suspend fun requestGrant(): ShizukuGrantState {
        if (currentState() == ShizukuGrantState.Unavailable) return currentState()
        bridge.requestPermission()
        return currentState()
    }
}
