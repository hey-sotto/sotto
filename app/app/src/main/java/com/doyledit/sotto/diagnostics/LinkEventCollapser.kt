// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.diagnostics

import java.lang.ref.WeakReference
import java.util.concurrent.CopyOnWriteArrayList

/**
 * Turns a plane's dial results into [LinkEvent]s with one rule for every plane: consecutive
 * identical failures (same class and HTTP status) fold into one event with `repeats`, written
 * when the streak ends, when a different failure or a success arrives, or when the streak has
 * run [streakFlushMillis] so a days-long outage still shows up while it is happening. The
 * backoff ladder dials every 2 to 60 s, so without this the 5,000 event cap would fill in hours.
 *
 * Successes can be rate limited with [okMinIntervalMillis] (the data plane sends one per
 * request, which is noise). Thread safe.
 *
 * Arguments:
 *     log: Where events go.
 *     plane: The plane every event from this collapser is tagged with.
 *     deviceContext: Read when a streak starts and when a success is recorded.
 *     clock: Wall-clock milliseconds.
 *     streakFlushMillis: How long a continuing streak may stay unwritten.
 *     okMinIntervalMillis: The least gap between two recorded successes (0 records all).
 */
class LinkEventCollapser(
    private val log: DiagnosticsLog,
    private val plane: LinkPlane,
    private val deviceContext: DeviceContextSource = DeviceContextSource.Unknown,
    private val clock: () -> Long = System::currentTimeMillis,
    private val streakFlushMillis: Long = DEFAULT_STREAK_FLUSH_MILLIS,
    private val okMinIntervalMillis: Long = 0L,
) {
    private class Streak(
        val startedAt: Long,
        val failure: LinkFailure,
        val httpStatus: Int?,
        val durationMillis: Long?,
        val context: DeviceContext,
        var repeats: Int,
    )

    private val lock = Any()

    init {
        registry.add(WeakReference(this))
    }

    private var streak: Streak? = null
    private var lastOkAt: Long? = null

    /**
     * Record a success. Writes any pending failure streak first.
     *
     * Arguments:
     *     durationMillis: How long the dial took, or null when not measured.
     */
    fun ok(durationMillis: Long? = null) =
        synchronized(lock) {
            val now = clock()
            val last = lastOkAt
            // A success held back by the rate limit leaves a failure streak running, so a stream that
            // opens and drops in a loop folds into one line instead of two per cycle. A negative gap
            // (the wall clock jumped back) counts as elapsed.
            if (last != null && now - last in 0 until okMinIntervalMillis) return@synchronized
            writeStreak()
            lastOkAt = now
            log.record(LinkEvent(now, plane, true, null, null, durationMillis, 1, deviceContext.current()))
        }

    /**
     * Record a failure from the exception it ended with, classified by [LinkFailureMapper].
     *
     * Arguments:
     *     error: The thrown error. Only its type and status are used.
     *     durationMillis: How long the attempt ran, or null when not measured.
     */
    fun failure(
        error: Throwable,
        durationMillis: Long? = null,
    ) {
        val (failure, status) = LinkFailureMapper.map(error)
        failure(failure, status, durationMillis)
    }

    /**
     * Record a failure whose class is already known.
     *
     * Arguments:
     *     failure: The failure class.
     *     httpStatus: The HTTP status for [LinkFailure.HTTP_STATUS], else null.
     *     durationMillis: How long the attempt or stream lived, or null when not measured.
     */
    fun failure(
        failure: LinkFailure,
        httpStatus: Int? = null,
        durationMillis: Long? = null,
    ) = synchronized(lock) {
        val now = clock()
        val current = streak
        if (current != null && current.failure == failure && current.httpStatus == httpStatus) {
            current.repeats += 1
            val age = now - current.startedAt
            if (age < 0 || age >= streakFlushMillis) writeStreak()
        } else {
            writeStreak()
            streak = Streak(now, failure, httpStatus, durationMillis, deviceContext.current(), 1)
        }
    }

    /** Drop the pending streak and the success rate limit's memory without writing anything. */
    internal fun discard() =
        synchronized(lock) {
            streak = null
            lastOkAt = null
        }

    internal fun writesTo(other: DiagnosticsLog): Boolean = log === other

    /** Write any pending streak now (an app stop, or the end of a loop). */
    fun flush() = synchronized(lock) { writeStreak() }

    private fun writeStreak() {
        val done = streak ?: return
        streak = null
        log.record(
            LinkEvent(
                atMillis = done.startedAt,
                plane = plane,
                ok = false,
                failure = done.failure,
                httpStatus = done.httpStatus,
                durationMillis = done.durationMillis,
                repeats = done.repeats,
                context = done.context,
            ),
        )
    }

    companion object {
        // Every live collapser, so an app stop can write the streaks still pending.
        private val registry = CopyOnWriteArrayList<WeakReference<LinkEventCollapser>>()

        /** Write every pending failure streak now. Called when the app goes to the background. */
        fun flushAll() {
            registry.removeAll { it.get() == null }
            registry.forEach { it.get()?.flush() }
        }

        /** Drop the pending streaks of every collapser that writes to [log]; called when it is cleared. */
        fun discardFor(log: DiagnosticsLog) {
            registry.forEach { ref -> ref.get()?.takeIf { it.writesTo(log) }?.discard() }
        }

        /** A continuing failure streak is written at least this often: 5 minutes. */
        const val DEFAULT_STREAK_FLUSH_MILLIS: Long = 5 * 60_000L

        /** The least gap between two recorded data-plane successes: one minute. */
        const val DATA_OK_MIN_INTERVAL_MILLIS: Long = 60_000L

        @Volatile
        private var dataPlane: LinkEventCollapser? = null

        /**
         * The process-wide collapser for the chat data plane. REST clients are built per call,
         * so the streak and the success rate limit must live outside them.
         *
         * Arguments:
         *     context: Any context; the application context is kept.
         */
        fun dataPlane(context: android.content.Context): LinkEventCollapser =
            dataPlane ?: synchronized(this) {
                dataPlane ?: LinkEventCollapser(
                    log = DiagnosticsLog.get(context),
                    plane = LinkPlane.DATA,
                    deviceContext = AndroidDeviceContextSource(context),
                    okMinIntervalMillis = DATA_OK_MIN_INTERVAL_MILLIS,
                ).also { dataPlane = it }
            }

        /** A collapser that writes nowhere: the default for clients built without a log. */
        val None: LinkEventCollapser = LinkEventCollapser(DiagnosticsLog.None, LinkPlane.DATA)
    }
}
