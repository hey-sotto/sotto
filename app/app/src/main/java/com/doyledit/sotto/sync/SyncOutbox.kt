// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.sync

import kotlinx.coroutines.channels.Channel

/**
 * The phone's local write path (docs/specs/sync.md section 1's "writes locally first, then
 * reconciles"). Everything the user changes on the phone goes through here: the record lands
 * in the [mirror] as dirty, and the live session, if there is one, is nudged to push it.
 *
 * The nudge is a conflated channel rather than a queue, because the session always pushes
 * whatever the mirror currently holds dirty; ten edits in a row need one wake-up, not ten.
 * With no session attached the signal is simply dropped and the edit waits in the mirror
 * until the next session drains and flushes, which is what makes an offline edit survive.
 *
 * Arguments:
 *     mirror: The mirror the local write is recorded in.
 */
class SyncOutbox(
    private val mirror: SyncMirror,
    private val deviceId: () -> String = { "" },
) {
    private val signals = Channel<Unit>(Channel.CONFLATED)

    /**
     * Record one local write and nudge the live session to push it.
     *
     * The writer id is stamped here from [deviceId], which the sidecar reports on every
     * successful greet, so the local copy carries the same last-write-wins tiebreaker the Mac
     * will store. It is blank only before this phone has ever reached its sidecar; the
     * session stamps that case on the way out, and the ack writes the stamped copy back.
     *
     * Arguments:
     *     change: The locally authored record, with its `updated_at` already stamped.
     */
    suspend fun write(change: SyncChange) {
        mirror.record(change.copy(updatedBy = change.updatedBy.ifBlank { deviceId() }))
        signals.trySend(Unit)
    }

    /**
     * Record a local value read from a store outside the mirror, only if it wins
     * last-write-wins against what the mirror holds (see [SyncMirror.seed]), and nudge the
     * live session to push it. The writer id is stamped as in [write].
     *
     * Arguments:
     *     change: The locally authored record, with its own `updated_at`.
     *
     * Returns:
     *     True when the record was stored, false when it lost and was dropped.
     */
    suspend fun seed(change: SyncChange): Boolean {
        val stored = mirror.seed(change.copy(updatedBy = change.updatedBy.ifBlank { deviceId() }))
        if (stored) signals.trySend(Unit)
        return stored
    }

    /** Wake the pusher without a new write (used when a session first drains). */
    fun poke() {
        signals.trySend(Unit)
    }

    /** Suspend until there is something worth pushing. */
    internal suspend fun awaitWrite() {
        signals.receive()
    }

    /**
     * Discard signals already queued. The pusher calls this immediately before it reads the
     * mirror, because a write made while no session was attached is already accounted for by
     * that read; leaving its signal queued would push the very same records a second time.
     */
    internal fun drainSignals() {
        while (signals.tryReceive().isSuccess) continue
    }
}
