// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.tools

import kotlinx.coroutines.channels.BufferOverflow
import kotlinx.coroutines.flow.MutableSharedFlow
import kotlinx.coroutines.flow.SharedFlow
import java.util.concurrent.atomic.AtomicBoolean

/**
 * A data-free, process-wide request for a runtime permission the tool loop cannot ask for itself
 * (it runs without an activity). The loop raises it; a screen that can show the system dialog
 * takes it. It carries no name, number or tool arguments, only that a grant is wanted.
 */
open class PermissionRequestSignal {
    private val mutableRequests =
        MutableSharedFlow<Unit>(extraBufferCapacity = 1, onBufferOverflow = BufferOverflow.DROP_OLDEST)

    /** One emission per refusal that needed the grant. */
    val requests: SharedFlow<Unit> = mutableRequests

    private val pending = AtomicBoolean(false)

    private val returned = AtomicBoolean(false)

    /**
     * Report that the permission screen the wake popup launches finished (allowed, refused or
     * backed out of). Launching an assistant activity hides the popup's session, so the screen
     * reopens the popup and the new one reads this with [takeReturned] to show the outcome.
     */
    fun answered() {
        returned.set(true)
    }

    /** Whether the permission screen finished since the last call; clears the flag. */
    fun takeReturned(): Boolean = returned.getAndSet(false)

    /** Raise a request. Never blocks. It stays pending until a screen takes it (see [takePending]). */
    fun raise() {
        pending.set(true)
        mutableRequests.tryEmit(Unit)
    }

    /**
     * Whether a request was raised since the last take, clearing it. A screen calls this when it
     * comes to the front, so a request raised while the app was in the background is asked then.
     */
    fun takePending(): Boolean = pending.getAndSet(false)
}

/** A `place_call` that resolved its contact but found `CALL_PHONE` off raises this (see `PlaceCallToolExecutor`). */
object CallPermissionRequests : PermissionRequestSignal()

/** The words around `CALL_PHONE`. Nothing here carries a contact or a number. */
object CallAccess {
    /**
     * What the owner is told when call permission is off.
     *
     * Arguments:
     *     blocked: Whether only the settings page can grant it now.
     */
    fun deniedMessage(blocked: Boolean): String =
        "Call permission is off, so sotto can't place calls. " +
            if (blocked) "To allow it, open settings and turn on Phone." else "Allow it to make calls."
}
