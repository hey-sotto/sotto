// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.voice

import org.junit.Assert.assertSame
import org.junit.Test

class HookSwapTest {
    private var slot: (() -> Unit)? = null

    private fun install(hook: () -> Unit) = swapHook({ slot }, { slot = it }, hook)

    @Test
    fun `disposing restores the previous hook`() {
        val first = {}
        slot = first
        val dispose = install {}

        dispose()

        assertSame(first, slot)
    }

    @Test
    fun `a loop that was overwritten does not clobber the newer hook on dispose`() {
        val disposeFirst = install {}
        val second = {}
        slot = second

        disposeFirst()

        assertSame(second, slot)
    }
}
