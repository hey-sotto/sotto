// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.tools

import org.junit.Assert.assertEquals
import org.junit.Test

/** [AssistantRoleWatcher] re-reports capabilities only when the Assistant role actually moved. */
class AssistantRoleWatcherTest {
    private var held = true
    private var reports = 0
    private val watcher = AssistantRoleWatcher({ held }) { reports += 1 }

    @Test
    fun theFirstCheckOnlySeedsTheBaseline() {
        watcher.check()

        assertEquals(0, reports)
    }

    @Test
    fun anUnchangedRoleReportsNothing() {
        watcher.check()
        watcher.check()

        assertEquals(0, reports)
    }

    @Test
    fun aChangedRoleReportsOncePerChange() {
        watcher.check()

        held = false
        watcher.check()
        watcher.check()
        assertEquals(1, reports)

        held = true
        watcher.check()
        assertEquals(2, reports)
    }
}
