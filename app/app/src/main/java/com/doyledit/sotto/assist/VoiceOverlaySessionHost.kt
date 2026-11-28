// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.assist

import androidx.lifecycle.Lifecycle
import androidx.lifecycle.LifecycleOwner
import androidx.lifecycle.LifecycleRegistry
import androidx.lifecycle.ViewModelStore
import androidx.lifecycle.ViewModelStoreOwner
import androidx.savedstate.SavedStateRegistry
import androidx.savedstate.SavedStateRegistryController
import androidx.savedstate.SavedStateRegistryOwner

/**
 * The owners a [android.widget.FrameLayout]-hosted `ComposeView` needs when it lives in a
 * [android.service.voice.VoiceInteractionSession] window rather than an activity (issue #388).
 *
 * A `ComposeView` resolves its [LifecycleOwner], [ViewModelStoreOwner], and
 * [SavedStateRegistryOwner] from the view tree; an activity supplies all three, but a session
 * window supplies none, so composing there throws "ViewTreeLifecycleOwner not found" without
 * this. The session drives the lifecycle by hand ([toResumed], [toDestroyed]) around the window
 * being shown and finished, and owns the [ViewModelStore] so the overlay's
 * [com.doyledit.sotto.chat.ConversationViewModel] is scoped to the one invocation and cleared
 * with it.
 *
 * This is deliberately not an activity: [android.service.voice.VoiceInteractionSession.showSession]
 * is the background-activity-start-exempt path an assistant uses to draw over the current app, so
 * the overlay must be a session window, and that window has no framework-provided owners.
 */
internal class VoiceOverlaySessionHost :
    LifecycleOwner,
    ViewModelStoreOwner,
    SavedStateRegistryOwner {
    private val lifecycleRegistry = LifecycleRegistry(this)
    private val savedStateController = SavedStateRegistryController.create(this)

    override val lifecycle: Lifecycle get() = lifecycleRegistry
    override val viewModelStore: ViewModelStore = ViewModelStore()
    override val savedStateRegistry: SavedStateRegistry get() = savedStateController.savedStateRegistry

    init {
        // Restore with no saved state: the overlay keeps nothing across invocations (a wake starts
        // a fresh turn), but the registry must be restored before the lifecycle reaches CREATED or
        // Compose's saveable-state wiring throws.
        savedStateController.performRestore(null)
        lifecycleRegistry.currentState = Lifecycle.State.CREATED
    }

    /** The window is on screen: run the composition and its lifecycle-aware collectors. */
    fun toResumed() {
        lifecycleRegistry.currentState = Lifecycle.State.RESUMED
    }

    /** The window is gone but the session may be kept warm: stop being a shown surface at once. */
    fun toHidden() {
        lifecycleRegistry.currentState = Lifecycle.State.CREATED
    }

    /** The session is finished: tear down the composition and clear the view-model store. */
    fun toDestroyed() {
        lifecycleRegistry.currentState = Lifecycle.State.DESTROYED
        viewModelStore.clear()
    }
}
