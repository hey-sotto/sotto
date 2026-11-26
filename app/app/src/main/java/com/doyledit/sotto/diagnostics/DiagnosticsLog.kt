// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.diagnostics

import android.content.Context
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow

/**
 * The phone's local diagnostics log: link events, wake scores and per-turn timing, bounded and
 * content free, kept on the phone and never sent anywhere (issue #464).
 */
interface DiagnosticsLog {
    /** Whether new events are being recorded. On by default; pausing keeps what is already there. */
    val enabled: StateFlow<Boolean>

    /**
     * Add [event]. Never blocks, never throws, and does nothing while the log is paused, so a
     * producer on the audio or dial path can call it freely.
     *
     * Arguments:
     *     event: The event to keep.
     */
    fun record(event: DiagnosticsEvent)

    /**
     * Add [event] only if the log has not been cleared since [clears] was read. A producer that
     * holds a half-built event across a clear (a turn, a near miss) reads [clears] when it starts
     * holding it and writes it with this, so the check and the write are one step.
     *
     * Arguments:
     *     event: The event to keep.
     *     clears: The value of [clears] when the producer began building the event.
     */
    fun recordUnlessCleared(
        event: DiagnosticsEvent,
        clears: Long,
    ) = record(event)

    /**
     * Pause or resume recording. Pausing does not clear the log.
     *
     * Arguments:
     *     on: True to record new events.
     */
    fun setEnabled(on: Boolean)

    /**
     * How many times the log has been cleared. A producer that holds a half-built event across a
     * clear (a turn, a near miss) compares this before writing it, so nothing from before an erase
     * lands in the emptied log.
     */
    val clears: Long get() = 0L

    /** The retained events, oldest first. */
    suspend fun snapshot(): List<DiagnosticsEvent>

    /** Drop every event from memory and disk. */
    suspend fun clear()

    /** The retained events as plain text, one line per event, oldest first. */
    suspend fun exportText(): String

    companion object {
        /** A log that keeps nothing: the default for producers built without one, and for tests. */
        val None: DiagnosticsLog = NoDiagnosticsLog

        /** The process-wide log over `diagnostics.jsonl` in the app's files directory. */
        fun get(context: Context): DiagnosticsLog = ProcessDiagnosticsLog.get(context)
    }
}

private object NoDiagnosticsLog : DiagnosticsLog {
    override val enabled: StateFlow<Boolean> = MutableStateFlow(false)

    override fun record(event: DiagnosticsEvent) = Unit

    override fun setEnabled(on: Boolean) = Unit

    override suspend fun snapshot(): List<DiagnosticsEvent> = emptyList()

    override suspend fun clear() = Unit

    override suspend fun exportText(): String = ""
}
