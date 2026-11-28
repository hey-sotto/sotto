// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.voice

import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.async
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.test.advanceTimeBy
import kotlinx.coroutines.test.currentTime
import kotlinx.coroutines.test.runCurrent
import kotlinx.coroutines.test.runTest
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/** A fast reply must wait for the Kokoro voice instead of being dropped while it loads. */
@OptIn(ExperimentalCoroutinesApi::class)
class VoiceReadinessTest {
    @Test
    fun a_loaded_voice_returns_at_once() =
        runTest {
            assertTrue(awaitVoiceLoaded(MutableStateFlow(true), boundMillis = 3_000))
            assertEquals(0L, currentTime)
        }

    @Test
    fun a_voice_that_loads_while_waiting_releases_the_wait_at_that_moment() =
        runTest {
            val loaded = MutableStateFlow(false)
            val waited = async { awaitVoiceLoaded(loaded, boundMillis = 3_000) }

            advanceTimeBy(1_200)
            runCurrent()
            assertFalse(waited.isCompleted)
            loaded.value = true
            runCurrent()

            assertTrue(waited.await())
            assertEquals(1_200L, currentTime)
        }

    @Test
    fun a_voice_that_never_loads_gives_up_at_the_bound_and_says_so() =
        runTest {
            val waited = async { awaitVoiceLoaded(MutableStateFlow(false), boundMillis = 3_000) }

            advanceTimeBy(2_999)
            runCurrent()
            assertFalse(waited.isCompleted)
            advanceTimeBy(1)
            runCurrent()

            assertFalse(waited.await())
            assertEquals(3_000L, currentTime)
        }
}
