// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.sync

import com.doyledit.sotto.tools.ToolPolicyWriteThrough
import com.doyledit.sotto.tools.ToolToggle
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.put

/**
 * The production [ToolPolicyWriteThrough]: a Tools-screen toggle becomes a `tool_toggle`
 * change in the sync outbox (docs/specs/sync.md section 7.4), which the live session pushes
 * to the Mac and which the Mac's own edits reconcile against under last-write-wins.
 *
 * This is what retires the interim one-way `PUT /v1/tools/policy` binding: that route could
 * only shout an edit at the Mac and had no way to hear a Mac-side edit or to learn that its
 * own write lost. A toggle written here is a first-class replicated row, so it converges,
 * survives being flipped offline (it waits dirty in the mirror until a session drains), and
 * is keyed by the deterministic [toolToggleId] both devices agree on.
 *
 * Scope is `global` here because the Tools screen edits the account-wide switch; a
 * per-project override is the same entity with the project id as its scope.
 *
 * Arguments:
 *     outbox: The local write path the record is recorded in.
 *
 * The row carries the stored toggle's own edit time and confirm setting, so what is
 * replicated is exactly what the phone kept.
 */
class SyncToolPolicyWriteThrough(
    private val outbox: SyncOutbox,
) : ToolPolicyWriteThrough {
    override suspend fun write(toggle: ToolToggle) {
        outbox.write(globalToggleChange(toggle))
    }
}

/**
 * The global-scope `tool_toggle` change record for a stored toggle (sync.md section 7.4),
 * carrying the toggle's own edit time and confirm setting.
 *
 * Arguments:
 *     toggle: The stored toggle.
 *
 * Returns:
 *     The upsert record, with a blank writer for the outbox or session to stamp.
 */
internal fun globalToggleChange(toggle: ToolToggle): SyncChange =
    SyncChange(
        entity = SyncEntity.ToolToggle,
        id = toolToggleId(SyncScope.GLOBAL, toggle.tool),
        op = SyncOp.Upsert,
        updatedAt = toggle.updatedAt,
        // Blank: only the sidecar knows this phone's endpoint id, so the outbox or the
        // session stamps it on the way out (sync.md section 4).
        updatedBy = "",
        fields =
            buildJsonObject {
                put("tool_id", toggle.tool)
                put("scope", SyncScope.GLOBAL)
                put("enabled", toggle.enabled)
                put("confirm", toggle.confirm)
            },
    )
