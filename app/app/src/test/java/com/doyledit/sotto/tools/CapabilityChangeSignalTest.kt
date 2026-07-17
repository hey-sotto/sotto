// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.tools

import app.cash.turbine.test
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.test.runTest
import org.junit.Test

/**
 * Unit tests for [CapabilityChangeSignal], the production composition of the "a grant may have
 * moved" signal that drives the phone's re-report (docs/specs/tools.md section 4.3). They cover
 * the two things the composition can get wrong: losing a poke that lands before the tool loop
 * subscribes, and mistaking the Shizuku flow's replayed current value for a change.
 */
@OptIn(ExperimentalCoroutinesApi::class)
class CapabilityChangeSignalTest {
    @Test
    fun aPokeBeforeAnySubscriberIsStillDelivered() =
        runTest {
            // The handler reports its opening caps.report (a real socket write) before it
            // subscribes, so a permission dialog resolving in that window must not be lost: the
            // grant would then go unreported for the whole life of the connection.
            val signal = CapabilityChangeSignal(MutableStateFlow(ShizukuGrantState.NotGranted))
            signal.poke()

            signal.changes.test {
                awaitItem()
                cancelAndIgnoreRemainingEvents()
            }
        }

    @Test
    fun aShizukuGrantChangeSignalsButItsCurrentValueDoesNot() =
        runTest {
            val shizuku = MutableStateFlow(ShizukuGrantState.NotGranted)
            val signal = CapabilityChangeSignal(shizuku)

            signal.changes.test {
                // The replayed current state is what the opening caps.report already carried.
                expectNoEvents()
                shizuku.value = ShizukuGrantState.Granted
                awaitItem()
                cancelAndIgnoreRemainingEvents()
            }
        }

    @Test
    fun everyPokeSignals() =
        runTest {
            val signal = CapabilityChangeSignal(MutableStateFlow(ShizukuGrantState.NotGranted))

            signal.changes.test {
                signal.poke()
                awaitItem()
                signal.poke()
                awaitItem()
                cancelAndIgnoreRemainingEvents()
            }
        }
}
