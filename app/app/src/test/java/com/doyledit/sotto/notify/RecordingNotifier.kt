// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.notify

/**
 * A [Notifier] double that records what reached the system tray, so the pure alert policy
 * ([AlertCenter], [LinkLossWatcher]) can be asserted without an Android notification manager.
 */
class RecordingNotifier : Notifier {
    /** Every alert posted, in order. */
    val posted = mutableListOf<SottoAlert>()

    /** Every slot cleared, in order. */
    val cleared = mutableListOf<AlertSlot>()

    override fun post(alert: SottoAlert) {
        posted.add(alert)
    }

    override fun clear(slot: AlertSlot) {
        cleared.add(slot)
    }
}
