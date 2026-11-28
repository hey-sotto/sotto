// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.transport

import java.io.ByteArrayOutputStream
import java.io.IOException
import java.io.InputStream
import java.util.concurrent.CountDownLatch
import java.util.concurrent.atomic.AtomicInteger

/**
 * A fake sidecar connection whose reads replay [script] and then block, like a half-open link,
 * until the connection is closed. A read released by close throws [IOException], as a real
 * closed socket does. Only the input shutdown releases a read, as on a real Unix socket. With
 * [eofAfterScript] the input ends instead, like a Mac that hung up.
 * [closeCalls] counts every call to the stream's close hook.
 */
class BlockingDuplex(
    script: ByteArray = ByteArray(0),
    private val eofAfterScript: Boolean = false,
) {
    private val closed = CountDownLatch(1)
    private var offset = 0
    private val bytes = script

    /** How many times the underlying close hook ran. */
    val closeCalls = AtomicInteger(0)

    /** The close steps that ran, in order. */
    val events: MutableList<String> = java.util.Collections.synchronizedList(mutableListOf())

    /** Everything the client wrote. */
    val written = ByteArrayOutputStream()

    /** True once the input was shut down (the read is released). */
    val isClosed: Boolean get() = closed.count == 0L

    private val input =
        object : InputStream() {
            override fun read(): Int {
                if (offset >= bytes.size) return awaitEnd()
                return bytes[offset++].toInt() and BYTE_MASK
            }

            override fun read(
                b: ByteArray,
                off: Int,
                len: Int,
            ): Int {
                val n = if (offset >= bytes.size) 0 else minOf(len, bytes.size - offset)
                if (n > 0) System.arraycopy(bytes, offset, b, off, n)
                offset += n
                return if (len == 0 || n > 0) n else awaitEnd()
            }
        }

    private fun awaitEnd(): Int {
        if (eofAfterScript) return -1
        closed.await()
        throw IOException("socket closed")
    }

    /** The connection to hand out from a [SidecarConnector]. */
    fun stream(): DuplexStream =
        DuplexStream(input, written) {
            // Same path as LocalSocketConnector. Like a real Unix socket, only the input shutdown
            // wakes a blocked read; a bare close does not.
            closeWakingReaders(
                shutdownInput = {
                    events += "shutdownInput"
                    closed.countDown()
                },
                shutdownOutput = { events += "shutdownOutput" },
                close = {
                    events += "close"
                    closeCalls.incrementAndGet()
                },
            )
        }

    private companion object {
        const val BYTE_MASK = 0xFF
    }
}
