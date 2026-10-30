// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.sync

import com.doyledit.sotto.tools.ToolPolicyStore
import com.doyledit.sotto.tools.ToolToggle
import kotlinx.serialization.json.JsonElement
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.booleanOrNull

/**
 * Keeps the Tools-screen toggles ([ToolPolicyStore]) and the replicated `tool_toggle` rows
 * (docs/specs/sync.md section 7.4) in step, both ways, under the last-write-wins rule of
 * section 4.1: the higher `updated_at` wins, an equal clock breaks on the higher writer id.
 *
 *  - [onRemote]: a global `tool_toggle` record the Mac sent, and that won in the mirror, is
 *    applied to the store when it beats the stored toggle, so an edit made on the Mac reaches
 *    the Tools screen and the phone's veto.
 *  - [afterDrain]: once a session has drained, every global tool is reconciled. A stored
 *    toggle that beats the mirror's record (or has none there) is seeded into the outbox with
 *    its own `updated_at`; a mirror record that beats the stored toggle (or has no toggle
 *    here) is applied to the store. The first sync is therefore the union of both sides ("on
 *    if on anywhere"), and a toggle flipped while the Mac was unreachable reaches it even if
 *    a relaunch emptied the in-memory mirror and lost the dirty record.
 *
 * Only global scope applies here: the phone's veto checks the global toggle alone, so a
 * project-scope row is the Mac's business. A `delete` is ignored too: the phone keeps no
 * tombstone for a global toggle, and only a project delete tombstones toggles (section 9.1).
 *
 * A stored toggle carries no writer id. One this phone edited was written by this phone, and
 * one applied from the Mac carries the Mac's exact clock, so an equal-clock comparison treats
 * the stored toggle as this phone's ([deviceId]); the only case that can misjudge is two
 * different Mac writers at the same millisecond, which LWW then settles on the next record.
 *
 * Arguments:
 *     store: The Tools-screen toggles.
 *     mirror: The sync mirror holding the Mac's records.
 *     outbox: The local write path the seed goes through.
 *     catalogTools: The tool names in the cached Mac catalog, read on erase so a tool the
 *         Mac has a row for that has not drained yet is recorded off as well.
 *     deviceId: This phone's endpoint id, the tiebreaker for a stored toggle.
 */
class ToolToggleSync(
    private val store: ToolPolicyStore,
    private val mirror: SyncMirror,
    private val outbox: SyncOutbox,
    private val catalogTools: suspend () -> Set<String> = { emptySet() },
    private val deviceId: suspend () -> String,
) : SyncSessionListener {
    override suspend fun onRemote(change: SyncChange) {
        val remote = RemoteToggle.from(change) ?: return
        // Under the store's policy lock, a tap is either wholly before this (in the store and
        // in the mirror, where it beats or nudges past the Mac's record) or wholly after it:
        // never in the store with its write-through still on the way to the mirror.
        store.withPolicyLock { reconcileRemote(change, remote) }
    }

    private suspend fun reconcileRemote(
        change: SyncChange,
        remote: RemoteToggle,
    ) {
        // Read the stored toggle before the winner check, and apply only if it is unchanged
        // (compare-and-set), as a second guard behind the lock.
        val stored = store.current()[remote.toggle.tool]
        // Only the mirror's winner speaks for the Mac: a record that lost there to a newer
        // local edit (still dirty, or nudged past it) must not reach the store.
        val winner = mirror.snapshot.value.records[change.id]?.change
        if (winner?.updatedAt != change.updatedAt || winner.updatedBy != change.updatedBy) return
        apply(remote, deviceId(), expected = stored)
    }

    /**
     * Erase the Tools-screen toggles (Settings "erase everything") without letting the Mac
     * switch them back on. Every tool with a global record on the phone or in the mirror, and
     * every tool in the cached Mac catalog (the Mac may hold an "on" row for one that has not
     * drained yet), is recorded off, stamped now, and written through the outbox, so the off beats the Mac's
     * older rows on both sides on the next sync instead of the next drain reading an empty
     * store as "never touched" and re-applying them (default deny). The mirror is then
     * emptied ([SyncMirror.reset]) keeping only those offs, so no other unpushed record or
     * dead letter reaches the next paired Mac. Run it with no sync session live
     * ([SyncEngine.withSessionsPaused]), or a late ack could write into the erased state.
     */
    suspend fun erase() {
        // One step under the policy lock: read the mirror's tools, clear the store, reset the
        // mirror. A reconcile that slipped in between could apply a Mac "on" to the store whose
        // mirror record the reset then drops, leaving the tool on with nothing to correct it.
        val cataloged = catalogTools()
        store.withPolicyLock {
            val mirrored =
                mirror.snapshot.value
                    .live(SyncEntity.ToolToggle)
                    .mapNotNull(RemoteToggle::from)
                    .mapTo(mutableSetOf()) { it.toggle.tool }
            val written = store.clearAllLocked(alsoTools = mirrored + cataloged)
            mirror.reset(keepDirty = written.mapTo(mutableSetOf()) { toolToggleId(SyncScope.GLOBAL, it.tool) })
        }
    }

    override suspend fun afterDrain() {
        // Under the policy lock for the same reason as [onRemote]: the reads of the store and
        // the mirror, and every apply and seed, see each local edit in both or in neither.
        store.withPolicyLock { reconcileAll() }
    }

    private suspend fun reconcileAll() {
        val me = deviceId()
        val local = store.current()
        val remote =
            mirror.snapshot.value
                .live(SyncEntity.ToolToggle)
                .mapNotNull(RemoteToggle::from)
                .associateBy { it.toggle.tool }
        for (tool in local.keys + remote.keys) {
            val mine = local[tool]
            val theirs = remote[tool]
            when {
                mine == null -> theirs?.let { apply(it, me, expected = null) }
                theirs == null -> seed(mine)
                sameEdit(mine, theirs.toggle) -> Unit
                theirs.beats(mine, me) -> apply(theirs, me, expected = mine)
                else -> seed(mine)
            }
        }
    }

    /**
     * Seed [mine] into the outbox, unless the Mac already dead-lettered this exact edit: a
     * rejected push is never retried automatically (sync.md 5.6), and re-seeding it on every
     * reconnect would only add one more dead letter each time. A later edit is a new value
     * and is seeded as usual.
     */
    private suspend fun seed(mine: ToolToggle) {
        val change = globalToggleChange(mine)
        val rejected =
            mirror.snapshot.value.deadLetters.any { letter ->
                letter.change.id == change.id &&
                    letter.change.updatedAt == change.updatedAt &&
                    letter.change.fields == change.fields
            }
        if (!rejected) outbox.seed(change)
    }

    /**
     * Store [remote] only if the stored toggle, read inside the same edit, is still
     * [expected] (what the caller compared against) and does not beat [remote]. The policy
     * lock already keeps a tap out of the window between the caller's read and this write;
     * the compare-and-set is a second guard against any other store writer. A tap matters
     * here because it stamps against the store, not the mirror, so it
     * can sit below [remote] here while the mirror has nudged the same edit above it.
     */
    private suspend fun apply(
        remote: RemoteToggle,
        me: String,
        expected: ToolToggle?,
    ) {
        store.applyRemote(remote.toggle) { stored ->
            stored == expected &&
                (stored == null || (!sameEdit(stored, remote.toggle) && remote.beats(stored, me)))
        }
    }

    private fun sameEdit(
        a: ToolToggle,
        b: ToolToggle,
    ): Boolean = a.updatedAt == b.updatedAt && a.enabled == b.enabled && a.confirm == b.confirm

    /** A global `tool_toggle` record from the Mac, read into the store's shape. */
    private class RemoteToggle(
        val toggle: ToolToggle,
        val updatedBy: String,
    ) {
        /** Whether this record beats [stored], taken as written by [me] (sync.md 4.1). */
        fun beats(
            stored: ToolToggle,
            me: String,
        ): Boolean =
            when {
                toggle.updatedAt != stored.updatedAt -> toggle.updatedAt > stored.updatedAt
                else -> updatedBy > me
            }

        companion object {
            private val CONFIRM_VALUES = setOf("always", "never", ToolToggle.CONFIRM_DEFAULT)

            /**
             * Read a usable global toggle out of [change], or null for anything else: another
             * entity, a delete, a project scope, an id that does not match its fields, or a
             * missing `enabled`. An unknown `confirm` is stored as `default` rather than
             * trusted, since the store only understands the three values of section 7.4.
             */
            fun from(change: SyncChange): RemoteToggle? {
                val fields = change.fields.takeIf { change.entity == SyncEntity.ToolToggle && !change.isDelete }
                val tool = fields?.let { string(it["tool_id"]) }
                val enabled = (fields?.get("enabled") as? JsonPrimitive)?.booleanOrNull
                val global =
                    tool != null &&
                        fields?.let { string(it["scope"]) } == SyncScope.GLOBAL &&
                        change.id == toolToggleId(SyncScope.GLOBAL, tool)
                if (!global || enabled == null) return null
                val confirm = fields?.let { string(it["confirm"]) }?.takeIf { it in CONFIRM_VALUES }
                return RemoteToggle(
                    ToolToggle(tool, enabled, change.updatedAt, confirm ?: ToolToggle.CONFIRM_DEFAULT),
                    change.updatedBy,
                )
            }

            /** A JSON string's content, or null for anything else (a malformed field). */
            private fun string(element: JsonElement?): String? {
                val primitive = element as? JsonPrimitive
                return primitive?.takeIf { it.isString }?.content
            }
        }
    }
}
