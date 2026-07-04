// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.tools

import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.test.UnconfinedTestDispatcher
import kotlinx.coroutines.test.runTest
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * Unit tests for [ShizukuGrantManager], driven by a fake bridge so the grant lifecycle is
 * exercised without a live Shizuku binder (docs/specs/tools.md sections 4.3 and 6.2). The
 * guarantees under test: the grant is off until explicitly requested, a request only prompts
 * when a binder is present, and the `caps.report` capability flag is held only when granted.
 */
@OptIn(ExperimentalCoroutinesApi::class)
class ShizukuGrantManagerTest {
    private class FakeShizukuBridge(
        initial: ShizukuBinderStatus = ShizukuBinderStatus.Absent,
        private val grantOnRequest: Boolean = true,
    ) : ShizukuBridge {
        private val backing = MutableStateFlow(initial)

        override val binderStatus: StateFlow<ShizukuBinderStatus> = backing.asStateFlow()

        var requestCount = 0
            private set

        override suspend fun requestPermission(): Boolean {
            requestCount++
            if (backing.value !is ShizukuBinderStatus.Alive) return false
            if (grantOnRequest) backing.value = ShizukuBinderStatus.Alive(permissionGranted = true)
            return (backing.value as ShizukuBinderStatus.Alive).permissionGranted
        }

        /** Simulate Shizuku starting up, optionally already holding the grant. */
        fun start(permissionGranted: Boolean = false) {
            backing.value = ShizukuBinderStatus.Alive(permissionGranted)
        }
    }

    @Test
    fun grantStateTracksTheBridge() =
        runTest(UnconfinedTestDispatcher()) {
            val bridge = FakeShizukuBridge()
            val manager = ShizukuGrantManager(bridge, backgroundScope)
            assertEquals(ShizukuGrantState.Unavailable, manager.grantState.value)

            bridge.start(permissionGranted = false)

            assertEquals(ShizukuGrantState.NotGranted, manager.grantState.value)
        }

    @Test
    fun requestGrantOnAbsentBinderDoesNotPrompt() =
        runTest {
            val bridge = FakeShizukuBridge(initial = ShizukuBinderStatus.Absent)
            val manager = ShizukuGrantManager(bridge, backgroundScope)

            val result = manager.requestGrant()

            assertEquals(ShizukuGrantState.Unavailable, result)
            assertEquals(0, bridge.requestCount)
            assertFalse(manager.capabilityGranted)
        }

    @Test
    fun requestGrantMovesNotGrantedToGranted() =
        runTest {
            val bridge = FakeShizukuBridge(initial = ShizukuBinderStatus.Alive(permissionGranted = false))
            val manager = ShizukuGrantManager(bridge, backgroundScope)
            assertEquals(ShizukuGrantState.NotGranted, manager.currentState())

            val result = manager.requestGrant()

            assertEquals(ShizukuGrantState.Granted, result)
            assertEquals(1, bridge.requestCount)
            assertTrue(manager.capabilityGranted)
        }

    @Test
    fun deniedRequestLeavesTheGrantUnheld() =
        runTest {
            val bridge =
                FakeShizukuBridge(
                    initial = ShizukuBinderStatus.Alive(permissionGranted = false),
                    grantOnRequest = false,
                )
            val manager = ShizukuGrantManager(bridge, backgroundScope)

            val result = manager.requestGrant()

            assertEquals(ShizukuGrantState.NotGranted, result)
            assertEquals(1, bridge.requestCount)
            assertFalse(manager.capabilityGranted)
        }
}
