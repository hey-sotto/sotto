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
        val signature = "override fun onStart()"
        val at = source.indexOf(signature)
        assertTrue("MainActivity must override onStart", at >= 0)
        val body = bodyAfter(source, source.indexOf('{', at))
        assertTrue(
            "MainActivity.onStart must call ToolLoopService.start(this)",
            body.contains("ToolLoopService.start(this)"),
        )
    }

    /** The text between the brace at [open] and its matching close brace. */
    private fun bodyAfter(
        source: String,
        open: Int,
    ): String {
        var depth = 0
        for (i in open until source.length) {
            when (source[i]) {
                '{' -> depth++
                '}' -> if (--depth == 0) return source.substring(open + 1, i)
            }
        }
        error("unbalanced braces after onStart")
    }
}
