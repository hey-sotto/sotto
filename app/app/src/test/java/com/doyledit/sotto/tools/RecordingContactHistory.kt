// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.tools

/** A [ContactHistory] that remembers every recorded key, for asserting what was counted. */
class RecordingContactHistory : ContactHistory {
    val recorded = mutableListOf<String>()

    override fun uses(): Map<String, ContactUse> {
        val counts = recorded.groupingBy { it }.eachCount()
        return counts.mapValues { ContactUse(it.value, 0L) }
    }

    override fun record(contactKey: String) {
        recorded += contactKey
    }
}
