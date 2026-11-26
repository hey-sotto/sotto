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

    /**
     * Decide what a start does. A cancelled capture still unwinding is never adopted: the start
     * is remembered and [end] reports it, so the caller begins a fresh capture then.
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

    /** Record a new running capture and return it. */
    fun begin(): Capture =
        synchronized(lock) {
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
     *     True when a start was deferred behind it and the caller must begin a fresh capture.
     */
    fun end(capture: Capture): Boolean =
        synchronized(lock) {
            if (running === capture) running = null
            pending.also { pending = false }
        }

    /**
     * Drop a start waiting on a cancelled capture (a stop that followed it).
     *
     * Returns:
     *     True when a start was waiting, so no capture will ever settle the state it published.
     */
    fun dropPending(): Boolean =
        synchronized(lock) {
            pending.also { pending = false }
        }

    /** Run [publish] only while [capture] may still publish. */
    inline fun publishIfLive(
        capture: Capture,
        publish: () -> Unit,
    ) {
        if (mayPublish(capture)) publish()
    }
}
