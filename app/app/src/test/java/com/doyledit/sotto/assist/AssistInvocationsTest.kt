// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.assist

import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Test

/**
 * Unit tests for [AssistInvocations], the latch between the activity's intent handling and the
 * composition (issue #289). The assist intent lands in `onCreate`/`onNewIntent`, before any
 * screen exists, so it waits here; exactly one collector may act on it, and an invocation that
 * waited too long (an assist-launched task resumed from recents much later) is dropped rather
 * than arming the microphone the user never asked for just then.
 */
class AssistInvocationsTest {
    private var now: Long = 0

    private fun invocations() = AssistInvocations(freshnessMillis = FRESHNESS_MILLIS, clock = { now })

    @Test
    fun `a signalled invocation stays pending until it is consumed`() {
        val invocations = invocations()
        assertNull(invocations.pending.value)

        now = 1_000
        invocations.signal(AssistMode.VOICE)

        assertEquals(AssistInvocation(AssistMode.VOICE, atMillis = 1_000), invocations.pending.value)
        assertEquals(AssistMode.VOICE, invocations.consume())
        assertNull(invocations.pending.value)
    }

    @Test
    fun `the mode the caller signalled is the mode the consumer gets`() {
        val invocations = invocations()
        invocations.signal(AssistMode.TEXT)

        assertEquals(AssistMode.TEXT, invocations.consume())
    }

    @Test
    fun `only the first consumer of an invocation acts on it`() {
        val invocations = invocations()
        invocations.signal(AssistMode.VOICE)

        assertNotNull(invocations.consume())
        assertNull(invocations.consume())
    }

    @Test
    fun `consuming without a pending invocation is a no-op`() {
        assertNull(invocations().consume())
    }

    @Test
    fun `a second gesture replaces the invocation still waiting`() {
        val invocations = invocations()
        invocations.signal(AssistMode.TEXT)
        now = 500
        invocations.signal(AssistMode.VOICE)

        assertEquals(AssistMode.VOICE, invocations.consume())
        assertNull(invocations.consume())
    }

    @Test
    fun `an invocation older than the freshness window is dropped rather than honored`() {
        val invocations = invocations()
        now = 1_000
        invocations.signal(AssistMode.VOICE)

        now = 1_000 + FRESHNESS_MILLIS + 1

        assertNull(invocations.consume())
        assertNull(invocations.pending.value)
    }

    @Test
    fun `an invocation at the edge of the freshness window is still honored`() {
        val invocations = invocations()
        now = 1_000
        invocations.signal(AssistMode.VOICE)

        now = 1_000 + FRESHNESS_MILLIS

        assertEquals(AssistMode.VOICE, invocations.consume())
    }

    private companion object {
        const val FRESHNESS_MILLIS = 10_000L
    }
}
