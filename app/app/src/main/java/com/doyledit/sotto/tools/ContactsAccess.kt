// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.tools

import kotlinx.coroutines.channels.BufferOverflow
import kotlinx.coroutines.flow.MutableSharedFlow
import kotlinx.coroutines.flow.SharedFlow
import java.util.concurrent.atomic.AtomicBoolean

/**
 * The decisions and words around `READ_CONTACTS`, the grant that lets a text or call to a name
 * find its number on the phone. The grant is never needed for a number, and the book is read only
 * on the phone: nothing here carries a contact or a number.
 *
 * A GrapheneOS Contact Scopes grant reads as granted and the same query then returns only the
 * contacts the owner shared, so no special path exists for it: an unshared name is simply not
 * found, which [RecipientResolver] says.
 */
object ContactsAccess {
    /** What to do about contacts access right now. */
    enum class Step {
        /** Held: nothing to ask. */
        None,

        /** Not held, and the system will still show its dialog. */
        Ask,

        /** Not held, and the system will no longer ask: only the app's settings page can grant it. */
        OpenSettings,
    }

    /**
     * Decide the step.
     *
     * Arguments:
     *     granted: Whether `READ_CONTACTS` is held now.
     *     blocked: Whether the system answered an earlier request with no dialog left to show.
     */
    fun step(
        granted: Boolean,
        blocked: Boolean,
    ): Step =
        when {
            granted -> Step.None
            blocked -> Step.OpenSettings
            else -> Step.Ask
        }

    /**
     * What the owner is told when contacts access is off: what stops working, what still works,
     * and how to fix it.
     *
     * Arguments:
     *     blocked: Whether only the settings page can grant it now.
     */
    fun deniedMessage(blocked: Boolean): String =
        "Contacts access is off, so sotto can't look up names for texts and calls. " +
            "A number still works. " +
            if (blocked) {
                "To allow it, open settings and turn on Contacts."
            } else {
                "Allow it to use names."
            }
}

/**
 * A process-wide signal that a turn needed contacts and the phone does not hold them. The tool
 * loop runs without an activity, so it cannot show the system dialog itself: it raises this and
 * the conversation screen, which can, asks (see `ContactsAccessPrompt`). It carries no data.
 */
object ContactsAccessRequests {
    private val mutableRequests =
        MutableSharedFlow<Unit>(extraBufferCapacity = 1, onBufferOverflow = BufferOverflow.DROP_OLDEST)

    /** One emission per lookup that was refused for want of contacts access. */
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
