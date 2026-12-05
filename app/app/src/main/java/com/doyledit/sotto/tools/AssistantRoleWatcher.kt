// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.tools

/**
 * Notices that the Assistant role moved while the app was away. Android tells no one, and sotto
 * reports `sms` to the Mac only while it holds the role (`CapabilityProbe`), so the app re-reads
 * the role each time it comes to the foreground and asks for a fresh `caps.report` when the value
 * changed. The first [check] only records the baseline, since the opening report is already fresh.
 *
 * Arguments:
 *     holdsAssistant: Whether sotto holds the Assistant role right now.
 *     onChanged: Called when the answer differs from the last check.
 */
class AssistantRoleWatcher(
    private val holdsAssistant: () -> Boolean,
    private val onChanged: () -> Unit,
) {
    private var last: Boolean? = null

    /** Re-read the role; call [onChanged] when it moved since the previous check. */
    @Synchronized
    fun check() {
        val now = holdsAssistant()
        val before = last
        last = now
        if (before != null && before != now) onChanged()
    }
}
