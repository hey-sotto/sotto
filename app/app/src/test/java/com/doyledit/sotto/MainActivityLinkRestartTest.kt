// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto

import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.File

/**
 * The tool link must be (re)started every time the activity becomes visible, not only on a cold
 * create: after a foreground-service timeout the process and a stopped activity survive, so
 * tapping the "link paused" notice or returning from recents runs `onStart` but not `onCreate`
 * (issue #438). Activity lifecycle needs a device, so this pins the call site in the source.
 */
class MainActivityLinkRestartTest {
    @Test
    fun onStartRestartsTheToolLink() {
        val source = File("src/main/java/com/doyledit/sotto/MainActivity.kt").readText()
        val body = source.substringAfter("override fun onStart()").substringBefore("\n    }\n")
        assertTrue(
            "MainActivity.onStart must call ToolLoopService.start(this)",
            body.contains("ToolLoopService.start(this)"),
        )
    }
}
