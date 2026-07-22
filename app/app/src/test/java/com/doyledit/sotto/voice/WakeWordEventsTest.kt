// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.voice

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * Unit tests for [WakeWordEvents], the latch between the hotword service and the UI (issue
 * #288). The service can fire while no screen is composed, so a wake has to wait rather than
 * be broadcast and lost, exactly one collector may act on it, and a wake that waited too long
 * is dropped rather than dropping the user into a live microphone long after they said it.
 */
class WakeWordEventsTest {
    private var now: Long = 0

    private fun events(): WakeWordEvents = WakeWordEvents(freshnessMillis = FRESHNESS_MILLIS, clock = { now })

    @Test
    fun `a signalled wake stays pending until it is consumed`() {
        val events = events()
        assertNull(events.pending.value)

        now = 1_000
        events.signal()

        assertEquals(1_000L, events.pending.value)
        assertTrue(events.consume())
        assertNull(events.pending.value)
    }

    @Test
    fun `only the first consumer of a wake acts on it`() {
        val events = events()
        events.signal()

        assertTrue(events.consume())
        assertFalse(events.consume())
    }

    @Test
    fun `consuming without a pending wake is a no-op`() {
        val events = events()

        assertFalse(events.consume())
        assertNull(events.pending.value)
    }

    @Test
    fun `a wake older than the freshness window is dropped rather than honored`() {
        val events = events()
        now = 1_000
        events.signal()

        now = 1_000 + FRESHNESS_MILLIS + 1

        assertFalse(events.consume())
        assertNull(events.pending.value)
    }

    @Test
    fun `a wake at the edge of the freshness window still counts`() {
        val events = events()
        now = 1_000
        events.signal()

        now = 1_000 + FRESHNESS_MILLIS

        assertTrue(events.consume())
    }

    private companion object {
        const val FRESHNESS_MILLIS = 30_000L
    }
}
