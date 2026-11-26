// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.voice

/**
 * The hooks several users install on one process-wide engine. The newest live hook is the one
 * that runs. When a user leaves, only its own hook is removed, so leaving in any order neither
 * clobbers a newer user's hook nor brings back the hook of a user who is already gone.
 */
internal class HookStack<T : Any> {
    private val hooks = mutableListOf<T>()

    @Volatile private var newest: T? = null

    /**
     * Add [hook] as the newest.
     *
     * Arguments:
     *     hook: The hook to run from now on.
     *
     * Returns:
     *     The removal to run when the installer goes away.
     */
    fun install(hook: T): () -> Unit {
        synchronized(hooks) {
            hooks += hook
            newest = hook
        }
        return {
            synchronized(hooks) {
                hooks.remove(hook)
                newest = hooks.lastOrNull()
            }
        }
    }

    /** The newest live hook, or null when none is installed. */
    fun top(): T? = newest
}
