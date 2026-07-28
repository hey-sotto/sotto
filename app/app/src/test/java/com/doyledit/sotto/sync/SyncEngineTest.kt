// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.sync

import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.launch
import kotlinx.coroutines.test.advanceTimeBy
import kotlinx.coroutines.test.runCurrent
import kotlinx.coroutines.test.runTest
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * The reconnect loop (docs/specs/sync.md section 10 step 7): a session that ends is retried
 * after the base delay, a dial that fails backs off exponentially, and the stream is always
 * closed. `test:ci`: the opener and session are doubles, so no sidecar is involved.
 */
@OptIn(ExperimentalCoroutinesApi::class)
class SyncEngineTest {
    @Test
    fun `a session that ends cleanly reconnects after the base delay`() =
        runTest {
            val streams = mutableListOf<FakeSyncStream>()
            val engine =
                SyncEngine(
                    opener = {
                        FakeSyncStream().also {
                            streams += it
                            it.endOfStream()
                        }
                    },
                    sessionFactory = { stream -> session(stream) },
                    baseReconnectDelayMillis = 2_000,
                )
            backgroundScope.launch { engine.run() }

            runCurrent()
            assertEquals(1, streams.size)
            assertTrue("the stream must be closed before re-dialing", streams.single().closed)

            advanceTimeBy(2_001)
            runCurrent()

            assertEquals(2, streams.size)
        }

    @Test
    fun `a failed dial backs off exponentially up to the ceiling`() =
        runTest {
            var dials = 0
            val engine =
                SyncEngine(
                    opener = {
                        dials += 1
                        throw SyncStreamException("no Mac is paired")
                    },
                    sessionFactory = { stream -> session(stream) },
                    baseReconnectDelayMillis = 1_000,
                    maxReconnectDelayMillis = 4_000,
                )
            backgroundScope.launch { engine.run() }
            runCurrent()

            assertEquals(1, dials)

            advanceTimeBy(1_001)
            runCurrent()
            assertEquals(2, dials)

            // The second wait is doubled, so the same 1 s does not buy another dial.
            advanceTimeBy(1_001)
            runCurrent()
            assertEquals(2, dials)

            advanceTimeBy(1_000)
            runCurrent()
            assertEquals(3, dials)
        }

    @Test
    fun `a session that throws is retried rather than ending the loop`() =
        runTest {
            var opens = 0
            val engine =
                SyncEngine(
                    opener = {
                        opens += 1
                        FakeSyncStream()
                    },
                    sessionFactory = { throw SyncProtocolException("the Mac sent garbage") },
                    baseReconnectDelayMillis = 2_000,
                )
            backgroundScope.launch { engine.run() }
            runCurrent()
            advanceTimeBy(2_001)
            runCurrent()

            assertEquals(2, opens)
        }

    private fun session(stream: SyncStream): SyncSession {
        val mirror = InMemorySyncMirror()
        return SyncSession(stream, mirror, SyncOutbox(mirror))
    }
}
