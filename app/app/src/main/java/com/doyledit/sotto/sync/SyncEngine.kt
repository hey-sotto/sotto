// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.sync

import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.currentCoroutineContext
import kotlinx.coroutines.delay
import kotlinx.coroutines.isActive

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
 */
class SyncEngine(
    private val opener: SyncStreamOpener,
    private val sessionFactory: (SyncStream) -> SyncSession,
    private val baseReconnectDelayMillis: Long = DEFAULT_BASE_RECONNECT_DELAY_MILLIS,
    private val maxReconnectDelayMillis: Long = DEFAULT_MAX_RECONNECT_DELAY_MILLIS,
) {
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
        val stream =
            runCatching { opener.open() }.getOrElse { failure ->
                rethrowIfFatal(failure)
                return false
            }
        try {
            runCatching { sessionFactory(stream).run() }.exceptionOrNull()?.let(::rethrowIfFatal)
        } finally {
            runCatching { stream.close() }
        }
        return true
    }

    /** Rethrow what the loop must not recover from: a cancellation or a non-[Exception]. */
    private fun rethrowIfFatal(failure: Throwable) {
        if (failure is CancellationException || failure !is Exception) throw failure
    }

    companion object {
        /** The pause before re-dialing after a session that ran: 2 s. */
        const val DEFAULT_BASE_RECONNECT_DELAY_MILLIS: Long = 2_000L

        /** The ceiling the failed-dial backoff doubles up to: 60 s. */
        const val DEFAULT_MAX_RECONNECT_DELAY_MILLIS: Long = 60_000L
    }
}
