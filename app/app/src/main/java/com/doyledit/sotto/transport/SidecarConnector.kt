// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.transport

import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineStart
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.awaitCancellation
import kotlinx.coroutines.coroutineScope
import kotlinx.coroutines.ensureActive
import kotlinx.coroutines.launch
import java.io.Closeable
import java.io.InputStream
import java.io.OutputStream
import java.util.concurrent.atomic.AtomicBoolean
import kotlin.coroutines.coroutineContext

/**
 * One raw duplex connection to the local sidecar's control socket (transport spec
 * section 2.2). The caller speaks NDJSON control frames on it, and after a
 * `tunnel.open` the same connection flips to raw passthrough to the Mac, so HTTP is
 * then written and read over the very same streams.
 *
 * @property input bytes from the sidecar (control replies, then the tunnelled response).
 * @property output bytes to the sidecar (control requests, then the tunnelled request).
 *
 * [close] is safe to call any number of times and from any thread (the cancellation watcher in
 * [closeOnCancel] races the normal close); [onClose] runs once.
 */
class DuplexStream(
    val input: InputStream,
    val output: OutputStream,
    private val onClose: () -> Unit = {},
) : Closeable {
    private val closed = AtomicBoolean(false)

    override fun close() {
        if (closed.compareAndSet(false, true)) onClose()
    }
}

/**
 * Run [block], which does blocking reads on this stream, and close the stream if the calling
 * coroutine is cancelled (a `withTimeout`, a cancelled scope). A blocking socket read ignores
 * cancellation, so without this a deadline cannot end a read on a half-open link; closing the
 * socket makes the read throw, and the cancellation then surfaces as a `CancellationException`
 * (never as a result). A [block] that finishes or fails by itself leaves the stream open for the
 * caller to close.
 *
 * Arguments:
 *     block: The work that reads this stream.
 * Returns:
 *     What [block] returns.
 */
suspend fun <T> DuplexStream.closeOnCancel(block: suspend () -> T): T =
    coroutineScope {
        val finished = AtomicBoolean(false)
        // Unconfined: on cancel the watcher resumes on the cancelling thread, so the close does
        // not wait for a dispatcher whose thread is the one stuck in the read.
        val watcher =
            launch(Dispatchers.Unconfined, start = CoroutineStart.UNDISPATCHED) {
                try {
                    awaitCancellation()
                } finally {
                    if (!finished.get()) runCatching { close() }
                }
            }
        try {
            block()
        } catch (cancelled: CancellationException) {
            throw cancelled
        } catch (
            @Suppress("TooGenericExceptionCaught") failure: Throwable,
        ) {
            // The close we caused makes the read throw an IOException. When the coroutine was
            // cancelled, that is the cancellation, not a transport fault, so report it as such.
            coroutineContext.ensureActive()
            throw failure
        } finally {
            finished.set(true)
            watcher.cancel()
        }
    }

/**
 * Open one connection, run [block] on it, and close it afterwards, including when the calling
 * coroutine is cancelled mid-read (see [closeOnCancel]). The socket is closed exactly once.
 *
 * Arguments:
 *     block: The exchange to run on the connection.
 * Returns:
 *     What [block] returns.
 */
suspend fun <T> SidecarConnector.useConnection(block: suspend (DuplexStream) -> T): T =
    open().use { connection -> connection.closeOnCancel { block(connection) } }

/**
 * Opens raw duplex connections to the local sidecar. Production supplies a socket
 * (a Unix domain socket, or the loopback TCP the sidecar's `hello` advertises when
 * embedded); tests supply an in-memory double. Each call yields a fresh connection,
 * since control and tunnelled data never share one (transport spec section 2.2).
 */
fun interface SidecarConnector {
    /**
     * Open one duplex connection to the sidecar control socket.
     *
     * @return the connection; the caller closes it when the exchange is done.
     */
    suspend fun open(): DuplexStream
}

/**
 * Close a socket so that a thread blocked reading it wakes up. Closing a Unix socket fd from
 * another thread does not wake a thread already inside `recvmsg` on it (the kernel keeps the file
 * open until that read returns), so the input is shut down first, which makes the read return EOF.
 * Each step is guarded, so a socket that is already closed or half-closed still gets the rest.
 *
 * Arguments:
 *     shutdownInput: Shuts down the read side (wakes a blocked read).
 *     shutdownOutput: Shuts down the write side.
 *     close: Releases the socket.
 */
fun closeWakingReaders(
    shutdownInput: () -> Unit,
    shutdownOutput: () -> Unit,
    close: () -> Unit,
) {
    // Every step runs even if an earlier one throws (an already-closed or half-closed socket).
    runCatching { shutdownInput() }
    runCatching { shutdownOutput() }
    runCatching { close() }
}
