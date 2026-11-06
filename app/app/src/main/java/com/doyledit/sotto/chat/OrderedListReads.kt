// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.chat

/**
 * Orders reads of a list against each other and against local changes. A read answers with
 * the list as it was when the Mac served it, so it must not land over a newer read, or over a
 * change (a rename, delete, pin, move) applied after the read began: that would bring a
 * deleted chat back or revert a change. A read that a newer read overtook is dropped; one that
 * a local change overtook is read again, up to [maxReads] times, since the change is already
 * on the Mac.
 *
 * Not thread-safe: every call must run on one thread (the owner's main dispatcher).
 *
 * Arguments:
 *     maxReads: How many times a read overtaken by a local change is retried before giving up.
 */
internal class OrderedListReads(private val maxReads: Int = DEFAULT_MAX_READS) {
    private var readsStarted = 0
    private var newestReadApplied = 0
    private var changesApplied = 0

    /**
     * Fetch the list and apply it unless something newer already landed.
     *
     * Arguments:
     *     fetch: Reads the list from the Mac.
     *     apply: Folds the fetched list into the owner's state.
     */
    suspend fun <T> read(
        fetch: suspend () -> T,
        apply: (T) -> Unit,
    ) {
        repeat(maxReads) {
            val read = ++readsStarted
            val changesBefore = changesApplied
            val value = fetch()
            if (read < newestReadApplied) return
            if (changesApplied == changesBefore) {
                newestReadApplied = read
                apply(value)
                return
            }
        }
    }

    /**
     * Apply a change the Mac confirmed, invalidating the reads in flight.
     *
     * Arguments:
     *     apply: Folds the change into the owner's state.
     */
    fun change(apply: () -> Unit) {
        changesApplied++
        apply()
    }

    private companion object {
        const val DEFAULT_MAX_READS = 3
    }
}
