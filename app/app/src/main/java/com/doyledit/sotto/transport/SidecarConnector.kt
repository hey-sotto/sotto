// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.transport

import java.io.Closeable
import java.io.InputStream
import java.io.OutputStream

/**
 * One raw duplex connection to the local sidecar's control socket (transport spec
 * section 2.2). The caller speaks NDJSON control frames on it, and after a
 * `tunnel.open` the same connection flips to raw passthrough to the Mac, so HTTP is
 * then written and read over the very same streams.
 *
 * @property input bytes from the sidecar (control replies, then the tunnelled response).
 * @property output bytes to the sidecar (control requests, then the tunnelled request).
 */
class DuplexStream(
    val input: InputStream,
    val output: OutputStream,
    private val onClose: () -> Unit = {},
) : Closeable {
    override fun close() = onClose()
}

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
