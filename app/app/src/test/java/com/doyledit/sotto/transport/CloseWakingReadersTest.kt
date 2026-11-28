// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.transport

import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.TimeoutCancellationException
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.withContext
import kotlinx.coroutines.withTimeout
import org.junit.Assert.assertEquals
import org.junit.Test
import java.io.IOException

/** The production close order for a `LocalSocket`: shut down both sides, then close. */
class CloseWakingReadersTest {
    @Test
    fun shutsDownInputThenOutputThenCloses() {
        val calls = mutableListOf<String>()

        closeWakingReaders(
            shutdownInput = { calls += "shutdownInput" },
            shutdownOutput = { calls += "shutdownOutput" },
            close = { calls += "close" },
        )

        assertEquals(listOf("shutdownInput", "shutdownOutput", "close"), calls)
    }

    @Test
    fun aThrowingShutdownDoesNotSkipTheRest() {
        val calls = mutableListOf<String>()

        closeWakingReaders(
            shutdownInput = {
                calls += "shutdownInput"
                throw IOException("already closed")
            },
            shutdownOutput = {
                calls += "shutdownOutput"
                throw IOException("already closed")
            },
            close = { calls += "close" },
        )

        assertEquals(listOf("shutdownInput", "shutdownOutput", "close"), calls)
    }

    @Test
    fun aThrowingCloseIsHarmless() {
        closeWakingReaders({}, {}, { throw IOException("already closed") })
    }

    @Test(timeout = 20_000)
    fun closeOnCancelTurnsTheReadFaultIntoTheCancellation() {
        // The read throws an IOException once the stream is closed; the caller must see the timeout.
        val connection = BlockingDuplex()
        val stream = connection.stream()

        val thrown =
            runCatching {
                runBlocking {
                    withTimeout(DEADLINE_MS) {
                        withContext(Dispatchers.IO) {
                            stream.closeOnCancel { stream.input.read() }
                        }
                    }
                }
            }.exceptionOrNull()

        assertEquals(TimeoutCancellationException::class.java, thrown?.javaClass)
        assertEquals(listOf("shutdownInput", "shutdownOutput", "close"), connection.events)
    }

    private companion object {
        const val DEADLINE_MS = 300L
    }
}
