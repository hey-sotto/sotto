// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.transport

import android.net.LocalSocket
import android.net.LocalSocketAddress
import kotlinx.coroutines.CoroutineDispatcher
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext

/**
 * The production [SidecarConnector]: it opens a fresh Unix-domain [LocalSocket] to
 * the dial-mode sidecar running in this app's process space (transport spec 2.2).
 * The sidecar binds a filesystem socket under the app's private dir, so the path is
 * reachable only by this app. Each call returns a new connection, since control and
 * tunnelled data never share one.
 *
 * @property socketPath absolute filesystem path of the sidecar's control socket,
 *     typically `context.filesDir/sidecar.sock`.
 */
class LocalSocketConnector(
    private val socketPath: String,
    private val ioDispatcher: CoroutineDispatcher = Dispatchers.IO,
) : SidecarConnector {
    override suspend fun open(): DuplexStream =
        withContext(ioDispatcher) {
            val socket = LocalSocket()
            socket.connect(LocalSocketAddress(socketPath, LocalSocketAddress.Namespace.FILESYSTEM))
            DuplexStream(socket.inputStream, socket.outputStream) {
                // A bare close() does not wake a thread blocked reading this socket, so shut it down first.
                closeWakingReaders(socket::shutdownInput, socket::shutdownOutput, socket::close)
            }
        }
}
