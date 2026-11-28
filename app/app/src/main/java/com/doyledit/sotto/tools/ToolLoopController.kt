// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.tools

import com.doyledit.sotto.diagnostics.DeviceContextSource
import com.doyledit.sotto.diagnostics.DiagnosticsLog
import com.doyledit.sotto.diagnostics.LinkEventCollapser
import com.doyledit.sotto.diagnostics.LinkFailure
import com.doyledit.sotto.diagnostics.LinkPlane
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
 *     baseReconnectDelayMillis: The pause before re-dialing after a connection that opened.
 *     maxReconnectDelayMillis: The ceiling the failed-dial backoff doubles up to.
 *     onDialResult: Told whether each dial opened a stream. This loop is the only part of the
 *         phone that watches the link continuously while the app is backgrounded, so it is
 *         what the link-loss alert is driven from (issue #301); it defaults to a no-op so a
 *         caller that does not care about the link stays unchanged.
 *     diagnostics: Where dial results and stream lifetimes go (issue #464).
 *     deviceContext: The phone state stamped on each event.
 *     clock: Wall-clock milliseconds, for events and stream lifetimes.
 */
@Suppress("LongParameterList")
class ToolLoopController(
    private val opener: ControlStreamOpener,
    private val handlerFactory: (ControlStream) -> ToolInvocationHandler,
    private val baseReconnectDelayMillis: Long = DEFAULT_BASE_RECONNECT_DELAY_MILLIS,
    private val maxReconnectDelayMillis: Long = DEFAULT_MAX_RECONNECT_DELAY_MILLIS,
    private val onDialResult: (Boolean) -> Unit = {},
    diagnostics: DiagnosticsLog = DiagnosticsLog.None,
    deviceContext: DeviceContextSource = DeviceContextSource.Unknown,
    private val clock: () -> Long = System::currentTimeMillis,
) {
    private val linkEvents =
        LinkEventCollapser(
            diagnostics,
            LinkPlane.CONTROL,
            deviceContext,
            clock,
            okMinIntervalMillis = RECONNECT_OK_MIN_INTERVAL_MILLIS,
        )

    /**
     * Run the connect-pump-reconnect loop until the calling scope is cancelled. Suspends for
     * the lifetime of the tool loop; the caller launches it in a scope it owns and cancels.
     * A benign per-connection failure (a dial that failed, a transport fault, even a socket
     * close that throws) is swallowed here so the loop always reconnects; only a fatal throw
     * (a cancellation, or a non-[Exception] [Error]) stops it.
     *
     * Reconnect backoff: after a connection that actually opened, the next retry waits
     * [baseReconnectDelayMillis]. Consecutive failed dials (an unpaired phone, or a Mac that
     * is asleep or off the network) double the wait up to [maxReconnectDelayMillis], so an
     * unreachable Mac lets the phone idle instead of waking the radio every couple of seconds.
     */
    suspend fun run() {
        var delayMillis = baseReconnectDelayMillis
        while (currentCoroutineContext().isActive) {
            val opened = runCatching { connectOnce() }.onFailure(::rethrowIfFatal).getOrDefault(false)
            if (opened) delayMillis = baseReconnectDelayMillis
            delay(delayMillis)
            if (!opened) delayMillis = (delayMillis * 2).coerceAtMost(maxReconnectDelayMillis)
        }
    }

    /**
     * Open one stream, pump it through a handler until it ends, and close it. Returns true when
     * a stream opened (so the caller resets the backoff), false when the dial failed (so the
     * caller backs off). A transport fault while pumping still counts as opened. The stream
     * close is itself guarded, since a real socket close can throw and must not abort the
     * reconnect loop. A fatal throw propagates out (after the stream is closed) to end [run].
     *
     * [onDialResult] is told the moment the dial resolves rather than when this returns, since
     * a healthy connection stays here for as long as it lives and a link watcher needs to hear
     * that it came up, not only that it later ended.
     */
    private suspend fun connectOnce(): Boolean {
        val dialStartedAt = clock()
        val stream =
            runCatching { opener.open() }.getOrElse { failure ->
                rethrowIfFatal(failure)
                // The dial failed (unpaired, or the sidecar is down); the caller backs off.
                onDialResult(false)
                linkEvents.failure(failure, (clock() - dialStartedAt).coerceAtLeast(0))
                return false
            }
        val openedAt = clock()
        onDialResult(true)
        linkEvents.ok((openedAt - dialStartedAt).coerceAtLeast(0))
        try {
            runCatching { handlerFactory(stream).run() }.exceptionOrNull()?.let(::rethrowIfFatal)
        } finally {
            runCatching { stream.close() }
        }
        // Reached only when the stream ended on its own (a cancellation threw past here).
        linkEvents.failure(LinkFailure.DROPPED, durationMillis = (clock() - openedAt).coerceAtLeast(0))
        return true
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
        /** A stream that opens and drops in a loop writes one ok per 30 s, not one per cycle. */
        const val RECONNECT_OK_MIN_INTERVAL_MILLIS: Long = 30_000L

        /** The pause before re-dialing after a connection that opened: 2 s. */
        const val DEFAULT_BASE_RECONNECT_DELAY_MILLIS: Long = 2_000L

        /** The ceiling the failed-dial backoff doubles up to: 60 s. */
        const val DEFAULT_MAX_RECONNECT_DELAY_MILLIS: Long = 60_000L
    }
}
