// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.tools

import com.doyledit.sotto.tools.control.ControlStream
import com.doyledit.sotto.tools.control.ControlStreamOpener
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.currentCoroutineContext
import kotlinx.coroutines.delay
import kotlinx.coroutines.isActive

/**
 * Keeps one tool-control stream to the Mac attached for as long as the caller's scope lives
 * (docs/specs/tools.md sections 3 and 4.3). It opens the stream through [opener], drives a
 * fresh [ToolInvocationHandler] over it (which reports `caps.report`, then pumps each inbound
 * `tool.invoke` and writes the terminal `tool.result` back), and, when the stream ends (a
 * clean end of stream or a transport fault), reconnects after [reconnectDelayMillis]. A new
 * handler is built per connection because a [ToolInvocationHandler] is bound to one stream.
 *
 * Lifecycle (docs/specs/tools.md section 3.7, CLAUDE.md's per-state scope rule): cancelling
 * the scope that runs [run] tears the loop down cleanly. The in-flight handler is cancelled,
 * the current stream is closed in the reconnect loop's `finally`, and the loop exits, so no
 * coroutine or socket outlives a foreground-service stop or a voice barge-in.
 *
 * Arguments:
 *     opener: Opens a fresh [ControlStream] to the paired Mac on each connect.
 *     handlerFactory: Builds the per-connection handler bound to the just-opened stream.
 *     reconnectDelayMillis: The pause before re-dialing after a drop or a failed open.
 */
class ToolLoopController(
    private val opener: ControlStreamOpener,
    private val handlerFactory: (ControlStream) -> ToolInvocationHandler,
    private val reconnectDelayMillis: Long = DEFAULT_RECONNECT_DELAY_MILLIS,
) {
    /**
     * Run the connect-pump-reconnect loop until the calling scope is cancelled. Suspends for
     * the lifetime of the tool loop; the caller launches it in a scope it owns and cancels.
     * A benign per-connection failure (a dial that failed, a transport fault, even a socket
     * close that throws) is swallowed here so the loop always reconnects; only a fatal throw
     * (a cancellation, or a non-[Exception] [Error]) stops it.
     */
    suspend fun run() {
        while (currentCoroutineContext().isActive) {
            runCatching { connectOnce() }.exceptionOrNull()?.let(::rethrowIfFatal)
            delay(reconnectDelayMillis)
        }
    }

    /**
     * Open one stream, pump it through a handler until it ends, and close it. A failed open
     * returns early so the caller retries after the delay; a transport fault falls through to
     * the same retry. The stream close is itself guarded, since a real socket close can throw
     * and must not abort the reconnect loop. A fatal throw propagates out (after the stream is
     * closed) to end [run].
     */
    private suspend fun connectOnce() {
        val stream =
            runCatching { opener.open() }.getOrElse { failure ->
                rethrowIfFatal(failure)
                // The dial failed (unpaired, or the sidecar is down); retry after the delay.
                return
            }
        try {
            runCatching { handlerFactory(stream).run() }.exceptionOrNull()?.let(::rethrowIfFatal)
        } finally {
            runCatching { stream.close() }
        }
    }

    /**
     * Rethrow a throw the loop must not recover from: a [CancellationException] (the scope was
     * cancelled, so the loop must stop) or a non-[Exception] [Error] such as an OOM (which the
     * handler itself is careful to propagate rather than mask). A plain [Exception] (a dropped
     * stream, a transport fault, a socket-close failure) is left for the caller to swallow and
     * reconnect from.
     */
    private fun rethrowIfFatal(failure: Throwable) {
        if (failure is CancellationException || failure !is Exception) throw failure
    }

    companion object {
        /** The pause before re-dialing after the stream ends or an open fails: 2 s. */
        const val DEFAULT_RECONNECT_DELAY_MILLIS: Long = 2_000L
    }
}
