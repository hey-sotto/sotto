// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.voice.macstt

import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.test.advanceTimeBy
import kotlinx.coroutines.test.currentTime
import kotlinx.coroutines.test.runCurrent
import kotlinx.coroutines.test.runTest
import org.junit.Assert.assertEquals
import org.junit.Test

@OptIn(ExperimentalCoroutinesApi::class)
class MacLinkRefresherTest {
    @Test
    fun probesAtOnceThenEvery30SecondsWhileForegroundAndStopsAfter() =
        runTest {
            val probe = FakeHealthProbe(LinkHealth(20, true))
            val policy = FakePolicy(true)
            val refresher = MacLinkRefresher(MacLinkStatus(probe) { currentTime }, policy, this)
            refresher.start()
            runCurrent()
            assertEquals(1, probe.calls)
            advanceTimeBy(30_001)
            assertEquals(2, probe.calls)
            refresher.start()
            advanceTimeBy(30_000)
            assertEquals(3, probe.calls)
            refresher.stop()
            advanceTimeBy(120_000)
            assertEquals(3, probe.calls)
        }

    @Test
    fun neverProbesWhileThePolicyIsOff() =
        runTest {
            val probe = FakeHealthProbe(LinkHealth(20, true))
            val refresher = MacLinkRefresher(MacLinkStatus(probe) { currentTime }, FakePolicy(false), this)
            refresher.start()
            advanceTimeBy(100_000)
            assertEquals(0, probe.calls)
            refresher.stop()
        }
}
