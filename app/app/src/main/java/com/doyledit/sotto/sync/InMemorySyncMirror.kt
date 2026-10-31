// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.sync

import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock

/**
 * The process-lifetime [SyncMirror] (docs/specs/sync.md section 1). It holds the mirrored
 * records in memory behind one [Mutex], which is what makes "apply the batch, then advance
 * the cursor" a single atomic step: a reader never observes a cursor above data that is not
 * there, and a crash simply loses the whole mirror rather than half of it.
 *
 * Durability is deliberately out of scope here. The mirror starts empty at cursor 0 on every
 * launch, so the first session backfills the whole change log (sync.md section 10 calls that
 * the same path as any pull, just from `cursor = 0`). That is correct but not cheap, and it
 * is why the Room-backed mirror the spec calls for is the follow-up to this seam: swapping
 * it in changes only which [SyncMirror] the graph builds, not the engine or the clients.
 */
@Suppress("TooManyFunctions") // implements SyncMirror, one method per sync step
class InMemorySyncMirror : SyncMirror {
    private val mutex = Mutex()
    private val state = MutableStateFlow(MirrorSnapshot())

    override val snapshot: StateFlow<MirrorSnapshot> = state.asStateFlow()

    override suspend fun cursor(): Long = state.value.cursor

    override suspend fun epoch(): String? = state.value.epoch

    override suspend fun applyBatch(
        changes: List<SyncChange>,
        nextCursor: Long,
    ) = mutex.withLock {
        state.update { current ->
            val records = current.records.toMutableMap()
            changes.forEach { change -> applyOne(records, change) }
            current.copy(records = records, cursor = nextCursor)
        }
    }

    override suspend fun replaceAll(
        changes: List<SyncChange>,
        nextCursor: Long,
        epoch: String?,
    ) = mutex.withLock {
        state.update { current ->
            // Everything the Mac sent, plus the local writes it has never seen: a resync
            // rebuilds the mirror from the canonical log, and dropping a write that was
            // never pushed would silently lose the user's edit rather than reconcile it.
            val records = mutableMapOf<String, MirroredRecord>()
            changes.forEach { change -> applyOne(records, change) }
            current.records.filterValues { it.dirty }.forEach { (id, pending) ->
                if (pending.change.wins(records[id]?.change)) records[id] = pending
            }
            current.copy(records = records, cursor = nextCursor, epoch = epoch)
        }
    }

    override suspend fun rememberEpoch(epoch: String?) =
        mutex.withLock {
            state.update { it.copy(epoch = epoch) }
        }

    override suspend fun record(change: SyncChange) =
        mutex.withLock {
            state.update { current ->
                val records = current.records.toMutableMap()
                val stored = records[change.id]?.change
                // A local write is the user's latest intent, so it must beat what it is
                // editing even when the wall clock has not moved (two taps inside the same
                // millisecond, or an edit of a row the Mac stamped in the future). Nudging
                // the clock forward is how LWW expresses "this replaces what I was looking
                // at"; dropping the write instead would silently lose the tap.
                val stamped =
                    if (stored != null && change.updatedAt <= stored.updatedAt) {
                        change.copy(updatedAt = stored.updatedAt + 1)
                    } else {
                        change
                    }
                records[change.id] = MirroredRecord(stamped, dirty = true)
                current.copy(records = records)
            }
        }

    override suspend fun seed(change: SyncChange): Boolean =
        mutex.withLock {
            var stored = false
            state.update { current ->
                if (!change.wins(current.records[change.id]?.change)) return@update current
                stored = true
                current.copy(records = current.records + (change.id to MirroredRecord(change, dirty = true)))
            }
            stored
        }

    override suspend fun reset(keepDirty: Set<String>) =
        mutex.withLock {
            state.update { current ->
                MirrorSnapshot(records = current.records.filter { (id, record) -> record.dirty && id in keepDirty })
            }
        }

    override suspend fun pending(): List<SyncChange> =
        state.value.records.values
            .filter { it.dirty }
            .map { it.change }
            // Parents before children, so the common case needs no dangling-reference
            // handling on the Mac even though section 7.6 lets it accept one.
            .sortedWith(compareBy({ it.entity.ordinal }, { it.updatedAt }))

    override suspend fun markApplied(
        pushed: SyncChange,
        seq: Long,
    ) = mutex.withLock {
        state.update { current ->
            val stored = current.records[pushed.id] ?: return@update current
            // A local edit made while the push was in flight carries a later clock and is
            // still unsent, so clearing its dirty flag here would strand it on the phone.
            if (stored.change.updatedAt != pushed.updatedAt) return@update current
            val records = current.records.toMutableMap()
            // Store the record as it was pushed, not as it was authored: the session stamped
            // the writer id onto it, and the local copy has to carry the same tiebreaker the
            // Mac now holds or the two would disagree on a later equal-clock comparison.
            records[pushed.id] = MirroredRecord(pushed.copy(seq = seq), dirty = false)
            current.copy(records = records)
        }
    }

    override suspend fun overwrite(winner: SyncChange) =
        mutex.withLock {
            state.update { current ->
                val records = current.records.toMutableMap()
                // applyOne keeps a newer local edit and clears a dirty record the winner is
                // identical to, which is the Mac reporting the push already held.
                applyOne(records, winner)
                // The cursor promises every seq up to it has been applied (section 6.2). A
                // winner at the very next seq keeps that promise, so adopting it saves a
                // re-pull; a winner further up may sit above live changes still in flight,
                // and jumping past them would make the next session pull from above them and
                // never see them. Such a winner leaves the cursor to the batches; pulling it
                // again later is harmless under LWW (section 5.6).
                val cursor = winner.seq?.takeIf { it == current.cursor + 1 } ?: current.cursor
                current.copy(records = records, cursor = cursor)
            }
        }

    override suspend fun deadLetter(
        pushed: SyncChange,
        reason: String,
    ) = mutex.withLock {
        state.update { current ->
            val stored = current.records[pushed.id] ?: return@update current
            // Same guard as markApplied: a newer local edit is still unsent and must not be
            // dead-lettered by the rejection of the edit it replaced.
            if (stored.change.updatedAt != pushed.updatedAt) return@update current
            val records = current.records.toMutableMap()
            records.remove(pushed.id)
            current.copy(
                records = records,
                deadLetters = current.deadLetters + DeadLetter(stored.change, reason),
            )
        }
    }
}

/**
 * Apply one record under LWW: a winning delete drops the row, a winning upsert stores it.
 *
 * A record identical to a dirty local one is applied too, although it only ties: that is the
 * phone's own push coming back (a drain after a lost `push_ack`, or a `stale` answer to a
 * re-push), so the push already landed and the record is clean. Skipping it on the tie would
 * leave it dirty forever, to be pushed, tied and answered `stale` again on every round.
 */
private fun applyOne(
    records: MutableMap<String, MirroredRecord>,
    change: SyncChange,
) {
    val stored = records[change.id]
    val ownPushReturned = stored != null && stored.dirty && change.isSameEditAs(stored.change)
    if (!ownPushReturned && !change.wins(stored?.change)) return
    if (change.isDelete) {
        // The Mac is the authority on deletion, so the phone keeps no tombstone of its own
        // (section 9): the row simply goes, and the delete has already won LWW here.
        records.remove(change.id)
    } else {
        records[change.id] = MirroredRecord(change, dirty = false)
    }
}
