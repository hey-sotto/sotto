// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.voice

/**
 * What [CaptureLedger.request] decided for a start.
 */
internal enum class CaptureStart {
    /** Nothing is running: begin a capture now. */
    BEGIN,

    /** A live capture is running and keeps going; its final is the caller's. */
    ADOPT,

    /** A cancelled capture is still unwinding; a fresh one begins when it ends. */
    DEFER,
}

/**
 * The bookkeeping of which capture is running and whether its transcript may still be published,
 * kept apart from the recorder so it can be tested on the JVM.
 *
 * Discarding is per capture, not a shared flag. A shared flag let a start that followed a cancel
 * (a question's capture cancelled, the voice loop reopening its mic at once) clear the discard of
 * a capture that was still unwinding, so its final landed as the loop's next utterance.
 */
internal class CaptureLedger {
    /** One capture. Its transcript is published only while [discarded] is false. */
    class Capture {
        @Volatile var discarded = false
    }

    private val lock = Any()
    private var running: Capture? = null
    private var pending = false

    // A capture [end] created for a deferred start that has not been launched yet.
    private var unlaunched: Capture? = null

    /**
     * Decide what a start does. A cancelled capture still unwinding is never adopted: the start
     * is remembered and [end] hands over a fresh capture when the old one releases the recorder.
     */
    fun request(): CaptureStart =
        synchronized(lock) {
            val current = running
            when {
                current == null -> CaptureStart.BEGIN
                current.discarded -> CaptureStart.DEFER.also { pending = true }
                else -> CaptureStart.ADOPT
            }
        }

    /**
     * Record a new running capture and return it, or null when one began since [request] said
     * BEGIN (two threads starting at once), in which case the caller adopts it.
     */
    fun begin(): Capture? =
        synchronized(lock) {
            if (running != null) return null
            pending = false
            Capture().also { running = it }
        }

    /** Discard the running capture's transcript and drop any start waiting on it. */
    fun cancel() {
        synchronized(lock) {
            running?.discarded = true
            pending = false
        }
    }

    /** Whether [capture] may still publish its partials and final. */
    fun mayPublish(capture: Capture): Boolean = !capture.discarded

    /**
     * Record that [capture] has released the recorder.
     *
     * Returns:
     *     The fresh capture to launch (through [launch]) when a start was deferred behind it, else
     *     null. It is already the running capture, so a start made meanwhile adopts it.
     */
    fun end(capture: Capture): Capture? =
        synchronized(lock) {
            if (running === capture) running = null
            if (!pending) return null
            pending = false
            Capture().also {
                running = it
                unlaunched = it
            }
        }

    /**
     * Claim the right to open the recorder for a capture [end] handed over.
     *
     * Returns:
     *     False when a stop arrived first and discarded it; the caller must not open the mic and
     *     calls [end] on it for any start that queued behind.
     */
    fun launch(capture: Capture): Boolean =
        synchronized(lock) {
            if (unlaunched === capture) unlaunched = null
            !capture.discarded
        }

    /**
     * Drop a start that has not opened the mic yet (a stop that followed it): one waiting on a
     * cancelled capture, or a capture [end] handed over but [launch] has not claimed.
     *
     * Returns:
     *     True when a start was dropped, so no capture will ever settle the state it published.
     */
    fun dropPending(): Boolean =
        synchronized(lock) {
            val handedOver = unlaunched
            handedOver?.discarded = true
            unlaunched = null
            (pending || handedOver != null).also { pending = false }
        }

    /** Run [publish] only while [capture] may still publish. */
    inline fun publishIfLive(
        capture: Capture,
        publish: () -> Unit,
    ) {
        if (mayPublish(capture)) publish()
    }
}
