// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.sync

import com.doyledit.sotto.diagnostics.DeviceContextSource
import com.doyledit.sotto.diagnostics.DiagnosticsLog
import com.doyledit.sotto.diagnostics.LinkEventCollapser
import com.doyledit.sotto.diagnostics.LinkFailure
import com.doyledit.sotto.diagnostics.LinkPlane
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineStart
import kotlinx.coroutines.Job
import kotlinx.coroutines.coroutineScope
import kotlinx.coroutines.currentCoroutineContext
import kotlinx.coroutines.delay
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock

/**
 * Keeps one `sotto/sync/1` session to the Mac attached for as long as the caller's scope
 * lives (docs/specs/sync.md section 10 step 7). It opens a stream through [opener], runs a
 * fresh [SyncSession] over it, and when the session ends (a clean end of stream, a dropped
 * link, or a protocol fault) reconnects after a backoff. Because the cursor is durable in
 * the mirror and `push` is idempotent under last-write-wins, resuming never loses or
 * double-applies a change, which is what lets the reconnect be this blunt.
 *
 * An unpaired phone, a sleeping Mac, or a sidecar that has no sync acceptor yet all fail the
 * dial; the loop simply backs off to [maxReconnectDelayMillis] and the phone keeps working
 * offline-first against its mirror.
 *
 * Arguments:
 *     opener: Opens a fresh [SyncStream] on each connect.
 *     sessionFactory: Builds the per-connection session bound to the just-opened stream.
 *     baseReconnectDelayMillis: The pause before re-dialing after a session that ran.
 *     maxReconnectDelayMillis: The ceiling the failed-dial backoff doubles up to.
 *     diagnostics: Where dial results and session lifetimes go (issue #464).
 *     deviceContext: The phone state stamped on each event.
 *     clock: Wall-clock milliseconds, for events and session lifetimes.
 */
@Suppress("LongParameterList")
class SyncEngine(
    private val opener: SyncStreamOpener,
    private val sessionFactory: (SyncStream) -> SyncSession,
    private val baseReconnectDelayMillis: Long = DEFAULT_BASE_RECONNECT_DELAY_MILLIS,
    private val maxReconnectDelayMillis: Long = DEFAULT_MAX_RECONNECT_DELAY_MILLIS,
    diagnostics: DiagnosticsLog = DiagnosticsLog.None,
    deviceContext: DeviceContextSource = DeviceContextSource.Unknown,
    private val clock: () -> Long = System::currentTimeMillis,
) {
    private val linkEvents =
        LinkEventCollapser(
            diagnostics,
            LinkPlane.SYNC,
            deviceContext,
            clock,
            okMinIntervalMillis = RECONNECT_OK_MIN_INTERVAL_MILLIS,
        )

    // Held while a session runs, and by withSessionsPaused, so the two never overlap.
    private val sessionGate = Mutex()

    // Guards the hand-off between a starting session and a pause: either the session is
    // registered first (and the pause stops it) or the pause is counted first (and the
    // session never starts).
    private val liveLock = Any()
    private var pauses = 0
    private var live: LiveSession? = null

    /** The running session's job and stream, so a pause can end it. */
    private class LiveSession(
        val job: Job,
        val stream: SyncStream,
    ) {
        fun stop() {
            job.cancel()
            // A blocking socket read does not see cancellation; closing the stream ends it.
            runCatching { stream.close() }
        }
    }

    /**
     * Run [block] with no sync session live: end the current one (if any), wait until it has
     * fully stopped, and keep a new one from starting until [block] returns. The settings
     * erase runs under this, so nothing the pre-erase session still had in flight (a late
     * `push_ack`, a buffered batch) can write into the erased state. The reconnect loop keeps
     * going afterwards; a session that was skipped is simply retried on the next dial.
     *
     * Arguments:
     *     block: The work that must not overlap a session.
     *
     * Returns:
     *     What [block] returns.
     */
    suspend fun <T> withSessionsPaused(block: suspend () -> T): T {
        synchronized(liveLock) {
            pauses += 1
            live?.stop()
        }
        try {
            return sessionGate.withLock { block() }
        } finally {
            synchronized(liveLock) { pauses -= 1 }
        }
    }

    /**
     * Run the connect-sync-reconnect loop until the calling scope is cancelled. A benign
     * per-connection failure is swallowed so the loop always reconnects; only a fatal throw
     * (a cancellation, or a non-[Exception] [Error]) stops it.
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
     * Open one stream, run a session over it, and close it. Returns true when a stream
     * opened (so the caller resets the backoff) and false when the dial failed. The close is
     * itself guarded, since a real socket close can throw and must not abort the loop.
     */
    private suspend fun connectOnce(): Boolean {
        val dialStartedAt = clock()
        val stream =
            runCatching { opener.open() }.getOrElse { failure ->
                rethrowIfFatal(failure)
                linkEvents.failure(failure, (clock() - dialStartedAt).coerceAtLeast(0))
                return false
            }
        val openedAt = clock()
        linkEvents.ok((openedAt - dialStartedAt).coerceAtLeast(0))
        try {
            sessionGate.withLock {
                runSession(stream)
                // An erase pause ends its session on purpose; that is not a drop.
                if (synchronized(liveLock) { pauses == 0 }) {
                    linkEvents.failure(LinkFailure.DROPPED, durationMillis = (clock() - openedAt).coerceAtLeast(0))
                }
            }
        } finally {
            runCatching { stream.close() }
        }
        return true
    }

    /** Run one session over [stream] unless a pause is in progress; a pause may end it. */
    private suspend fun runSession(stream: SyncStream) =
        coroutineScope {
            val job =
                launch(start = CoroutineStart.LAZY) {
                    runCatching { sessionFactory(stream).run() }.exceptionOrNull()?.let(::rethrowIfFatal)
                }
            val admitted =
                synchronized(liveLock) {
                    (pauses == 0).also { if (it) live = LiveSession(job, stream) }
                }
            if (!admitted) {
                job.cancel()
                return@coroutineScope
            }
            try {
                job.start()
                job.join()
            } finally {
                synchronized(liveLock) { if (live?.job === job) live = null }
            }
        }

    /** Rethrow what the loop must not recover from: a cancellation or a non-[Exception]. */
    private fun rethrowIfFatal(failure: Throwable) {
        if (failure is CancellationException || failure !is Exception) throw failure
    }

    companion object {
        /** A session that opens and drops in a loop writes one ok per 30 s, not one per cycle. */
        const val RECONNECT_OK_MIN_INTERVAL_MILLIS: Long = 30_000L

        /** The pause before re-dialing after a session that ran: 2 s. */
        const val DEFAULT_BASE_RECONNECT_DELAY_MILLIS: Long = 2_000L

        /** The ceiling the failed-dial backoff doubles up to: 60 s. */
        const val DEFAULT_MAX_RECONNECT_DELAY_MILLIS: Long = 60_000L
    }
}
