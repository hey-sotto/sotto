// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.ui.conversation

import androidx.arch.core.executor.ArchTaskExecutor
import androidx.arch.core.executor.TaskExecutor
import com.doyledit.sotto.assist.VoiceOverlaySessionHost
import com.doyledit.sotto.voice.DictationEngine
import com.doyledit.sotto.voice.DictationOwnership
import com.doyledit.sotto.voice.DictationState
import kotlinx.coroutines.flow.MutableStateFlow
import org.junit.After
import org.junit.Assert.assertNull
import org.junit.Assert.assertSame
import org.junit.Before
import org.junit.Test

/**
 * A voice surface's ownership follows the lifecycle events its window really gets. The overlay's
 * recomposer pauses at ON_STOP, so ownership cannot wait for a recomposition to notice.
 */
class VoiceLoopOwnershipTest {
    private val engine =
        object : DictationEngine {
            override val state = MutableStateFlow(DictationState())

            override fun start(
                handsFree: Boolean,
                contactBias: Boolean,
            ) = Unit

            override fun cancel() = Unit

            override suspend fun awaitReleased() = Unit
        }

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
    fun hidingTheOverlayWindowReturnsOwnershipWithoutARecomposition() {
        val ownership = DictationOwnership(engine)
        val inApp = Any()
        val overlay = Any()
        ownership.show(inApp)
        val host = VoiceOverlaySessionHost()
        host.lifecycle.bindDictationOwnership(ownership, overlay, enabled = true)

        host.toResumed()
        assertSame("the shown overlay owns the engine", overlay, ownership.owner.value)

        host.toHidden()
        assertSame("the hidden overlay hands it back at once", inApp, ownership.owner.value)
    }

    @Test
    fun aRecreatedSurfaceStartsBelowAShownOverlay() {
        val ownership = DictationOwnership(engine)
        val overlay = Any()
        val recreated = Any()
        val overlayHost = VoiceOverlaySessionHost()
        overlayHost.lifecycle.bindDictationOwnership(ownership, overlay, enabled = true)
        overlayHost.toResumed()
        val activity = VoiceOverlaySessionHost()

        activity.lifecycle.bindDictationOwnership(ownership, recreated, enabled = true, recreated = true)
        activity.toResumed()

        assertSame("the overlay still owns", overlay, ownership.owner.value)
        overlayHost.toHidden()
        assertSame("the recreated surface takes over when it goes", recreated, ownership.owner.value)
    }

    @Test
    fun theQuietJoinIsOneShotNotEveryLaterStart() {
        val ownership = DictationOwnership(engine)
        val overlay = Any()
        val inApp = Any()
        val activity = VoiceOverlaySessionHost()
        activity.lifecycle.bindDictationOwnership(ownership, inApp, enabled = true, recreated = true)
        activity.toResumed()
        // Home, then the overlay over the launcher, then Sotto comes back while the overlay is up.
        activity.toHidden()
        val overlayHost = VoiceOverlaySessionHost()
        overlayHost.lifecycle.bindDictationOwnership(ownership, overlay, enabled = true)
        overlayHost.toResumed()

        activity.toResumed()

        assertSame("a later start is a real show and goes on top", inApp, ownership.owner.value)
    }

    @Test
    fun aDestroyedOverlayLeavesTheStack() {
        val ownership = DictationOwnership(engine)
        val overlay = Any()
        val host = VoiceOverlaySessionHost()
        host.lifecycle.bindDictationOwnership(ownership, overlay, enabled = true)
        host.toResumed()

        host.toDestroyed()

        assertNull(ownership.owner.value)
    }

    @Test
    fun aDisabledSurfaceIsNeverShown() {
        val ownership = DictationOwnership(engine)
        val host = VoiceOverlaySessionHost()
        host.lifecycle.bindDictationOwnership(ownership, Any(), enabled = false)

        host.toResumed()

        assertNull(ownership.owner.value)
    }

    @Test
    fun unbindingLeavesTheStackAndStopsFollowingTheLifecycle() {
        val ownership = DictationOwnership(engine)
        val overlay = Any()
        val host = VoiceOverlaySessionHost()
        val unbind = host.lifecycle.bindDictationOwnership(ownership, overlay, enabled = true)
        host.toResumed()

        unbind()
        host.toHidden()
        host.toResumed()

        assertNull(ownership.owner.value)
    }
}
