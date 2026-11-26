// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.assist

import androidx.arch.core.executor.ArchTaskExecutor
import androidx.arch.core.executor.TaskExecutor
import androidx.lifecycle.Lifecycle
import org.junit.After
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test

/** The overlay host's lifecycle is what ties the overlay's dictation ownership to the window. */
class VoiceOverlaySessionHostTest {
    // The registry insists on the main thread, and a JVM test has no main looper: run it inline.
    @Before
    fun inlineMainThread() {
        ArchTaskExecutor.getInstance().setDelegate(
            object : TaskExecutor() {
                override fun executeOnDiskIO(runnable: Runnable) = runnable.run()

                override fun postToMainThread(runnable: Runnable) = runnable.run()

                override fun isMainThread(): Boolean = true
            },
        )
    }

    @After
    fun restoreExecutor() {
        ArchTaskExecutor.getInstance().setDelegate(null)
    }

    @Test
    fun hidingTheWindowDropsTheHostBelowStartedWithoutWaitingForDestroy() {
        val host = VoiceOverlaySessionHost()
        host.toResumed()
        assertTrue(host.lifecycle.currentState.isAtLeast(Lifecycle.State.STARTED))

        host.toHidden()

        assertFalse(
            "a hidden session kept warm must not stay the dictation owner",
            host.lifecycle.currentState.isAtLeast(Lifecycle.State.STARTED),
        )
    }
}
