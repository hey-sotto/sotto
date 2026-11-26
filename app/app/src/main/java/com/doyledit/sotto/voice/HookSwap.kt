// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.voice

/**
 * Install [hook] in a slot that a process-wide engine shares between several users, and return
 * the function that undoes it. Undoing restores what was there before, and only if [hook] is still
 * the installed one, so a later user's hook is never overwritten by an earlier user's cleanup.
 *
 * Arguments:
 *     get: Reads the slot.
 *     set: Writes the slot.
 *     hook: The hook to install.
 *
 * Returns:
 *     The cleanup to run when the installer goes away.
 */
internal fun <T> swapHook(
    get: () -> T,
    set: (T) -> Unit,
    hook: T,
): () -> Unit {
    val previous = get()
    set(hook)
    return { if (get() === hook) set(previous) }
}
