// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.sync

import kotlinx.coroutines.flow.StateFlow

/**
 * One record the phone mirrors, plus the local replication bookkeeping the Mac never sees.
 *
 * Arguments:
 *     change: The winning change record for this id.
 *     dirty: True while a local write has not been acknowledged by the Mac. A dirty record
 *         is pushed on every session until an ack clears it (sync.md section 10 step 5).
 */
data class MirroredRecord(
    val change: SyncChange,
    val dirty: Boolean = false,
)

/** A pushed change the Mac refused, held for the user to see (sync.md section 5.6). */
data class DeadLetter(
    val change: SyncChange,
    val reason: String,
)

/** An immutable read view of the mirror, the shape the UI-facing clients render. */
data class MirrorSnapshot(
    val records: Map<String, MirroredRecord> = emptyMap(),
    val cursor: Long = 0L,
    val epoch: String? = null,
    val deadLetters: List<DeadLetter> = emptyList(),
) {
    /** Every live (non-tombstoned) record of [entity]. */
    fun live(entity: SyncEntity): List<SyncChange> =
        records.values
            .map { it.change }
            .filter { it.entity == entity && !it.isDelete }
}

/**
 * The phone's offline-first mirror of the Mac's canonical store (docs/specs/sync.md section
 * 1). It is the phone's read source and its write buffer: the UI reads rows from here, a
 * local edit lands here first and is marked dirty, and [SyncSession] reconciles it against
 * the Mac under last-write-wins.
 *
 * Two invariants the implementations must hold, both from section 5.4:
 *
 *  - Applying a batch and advancing the cursor is **atomic**. A crash must never strand the
 *    cursor above data that was not applied, because the phone would then never pull it.
 *  - A full resync clears the mirror **only after** the replacement pull has fully drained,
 *    so an interrupted resync leaves the old mirror intact rather than an empty one.
 */
@Suppress("TooManyFunctions") // one method per step of the sync.md section 10 flow
interface SyncMirror {
    /** The observable read view the projects and tool-policy clients render. */
    val snapshot: StateFlow<MirrorSnapshot>

    /** The highest `seq` durably applied, or 0 for "I have nothing" (sync.md 5.1). */
    suspend fun cursor(): Long

    /** The store epoch last synced against, or null if the phone has never synced. */
    suspend fun epoch(): String?

    /**
     * Apply one incoming batch under last-write-wins and advance the cursor, atomically.
     *
     * Arguments:
     *     changes: The batch's records, ascending by `seq`.
     *     nextCursor: The cursor to store once every record is applied.
     */
    suspend fun applyBatch(
        changes: List<SyncChange>,
        nextCursor: Long,
    )

    /**
     * Replace the whole mirror with a drained full-resync pull (sync.md section 5.2).
     *
     * Arguments:
     *     changes: Every record the resync pull returned.
     *     nextCursor: The cursor the drained pull ended on.
     *     epoch: The Mac's current store epoch.
     */
    suspend fun replaceAll(
        changes: List<SyncChange>,
        nextCursor: Long,
        epoch: String?,
    )

    /** Record the Mac's epoch without touching data (the ordinary, non-resync handshake). */
    suspend fun rememberEpoch(epoch: String?)

    /**
     * Record one local write: apply it under LWW and mark it dirty so the next session
     * pushes it. A local write that loses to what the Mac already sent is dropped.
     *
     * Arguments:
     *     change: The locally authored record.
     */
    suspend fun record(change: SyncChange)

    /**
     * Record a local value that was read from a store outside the mirror, as a dirty write,
     * but only when it beats the stored record under last-write-wins. Unlike [record] it is
     * never nudged forward: a seed carries the time the value was last edited, so a newer
     * record (a tap that landed after the value was read, or a Mac edit) must keep winning.
     *
     * Arguments:
     *     change: The locally authored record, with its own `updated_at`.
     *
     * Returns:
     *     True when the record was stored, false when it lost and was dropped.
     */
    suspend fun seed(change: SyncChange): Boolean

    /**
     * Empty the mirror for the settings erase: drop every record, the cursor, the epoch and
     * the dead letters, keeping only the dirty records named in [keepDirty]. Unlike
     * [replaceAll], unpushed local writes are dropped too, so nothing the phone authored
     * before the erase reaches the next paired Mac except what the erase itself kept.
     *
     * Arguments:
     *     keepDirty: Ids of dirty records to keep (the erase's tool-toggle offs).
     */
    suspend fun reset(keepDirty: Set<String>)

    /** Every dirty record awaiting a push, parents before children (sync.md section 5.5). */
    suspend fun pending(): List<SyncChange>

    /**
     * Clear the dirty flag on an `applied` push result and store the assigned `seq`.
     *
     * Arguments:
     *     pushed: The record as it was pushed. A local edit made while the push was in
     *         flight leaves a newer record under the same id, and that one is still dirty:
     *         the ack acknowledges the edit that was sent, not the one that replaced it.
     *     seq: The sequence the Mac assigned.
     */
    suspend fun markApplied(
        pushed: SyncChange,
        seq: Long,
    )

    /**
     * Reconcile a record the Mac says lost last-write-wins with the winner it returned
     * (sync.md 5.6). The winner is stored unless a newer local edit now beats it. The cursor
     * advances to the winner's `seq` only when that is the next seq after it, since a higher
     * winner can sit above live changes not yet delivered; otherwise the batches move it. A
     * winner identical to the dirty record (the Mac already held this very push) clears it.
     */
    suspend fun overwrite(winner: SyncChange)

    /**
     * Move a `rejected` push to the dead-letter list; it is never retried automatically.
     *
     * Arguments:
     *     pushed: The record as it was pushed. A local edit made while the push was in flight
     *         leaves a newer record under the same id, and that one is still unsent: the
     *         rejection answers the edit that was sent, not the one that replaced it.
     *     reason: The Mac's reason for refusing it.
     */
    suspend fun deadLetter(
        pushed: SyncChange,
        reason: String,
    )
}
