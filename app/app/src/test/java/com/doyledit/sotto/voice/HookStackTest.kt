// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.voice

import org.junit.Assert.assertNull
import org.junit.Assert.assertSame
import org.junit.Test

class HookStackTest {
    private val stack = HookStack<() -> Unit>()

    @Test
    fun `the newest live hook is the one that runs`() {
        val first = {}
        val second = {}
        stack.install(first)
        stack.install(second)

        assertSame(second, stack.top())
    }

    @Test
    fun `leaving in the same order falls back to the earlier live hook`() {
        val first = {}
        val second = {}
        stack.install(first)
        val removeSecond = stack.install(second)

        removeSecond()

        assertSame(first, stack.top())
    }

    @Test
    fun `leaving out of order never brings back a hook whose owner is gone`() {
        val first = {}
        val second = {}
        val removeFirst = stack.install(first)
        val removeSecond = stack.install(second)

        removeFirst()
        removeSecond()

        assertNull(stack.top())
    }
}
