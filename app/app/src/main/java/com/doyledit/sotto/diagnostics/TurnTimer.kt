// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.diagnostics

/** The moments of a turn the timer stamps. Each is stamped once per turn. */
enum class TurnStage { WAKE, MIC_OPEN, SPEECH_END, FINAL_TRANSCRIPT, FIRST_BYTE, FIRST_AUDIO }

/**
 * Times one turn at a time and records a [TurnEvent] when it ends (issue #464). It holds stage
 * stamps and a mode, never a turn id or any text, so nothing about what was said can reach the
 * log. [mark] and [finish] only read the clock and write a few longs under a short lock, so the
 * voice loop and the stream collector can call them freely.
 *
 * A turn starts at [begin] (the owner invoked: wake, hold to talk, a typed send) and ends at
 * [finish]. A voice turn that succeeded stays held after [finish] until the first spoken audio
 * ([TurnStage.FIRST_AUDIO]) or [settle], because a short reply can finish streaming before the
 * phone starts speaking it. A failed turn is recorded at once with the stages it reached.
 *
 * Arguments:
 *     log: Where the finished [TurnEvent] goes.
 *     clock: Milliseconds, for stamps and the event time.
 */
class TurnTimer(
    private val log: DiagnosticsLog,
    private val clock: () -> Long,
) {
    private class Turn(val mode: TurnMode) {
        val stamps = LongArray(TurnStage.entries.size) { UNSET }
        var servedBy = ServedBy.MAC
        var ok = true
        var failure: LinkFailure? = null
        var finished = false

        fun has(stage: TurnStage) = stamps[stage.ordinal] != UNSET

        fun gap(
            from: TurnStage,
            to: TurnStage,
        ): Long? = if (has(from) && has(to)) (stamps[to.ordinal] - stamps[from.ordinal]).coerceAtLeast(0) else null
    }

    private var turn: Turn? = null

    /** Whether a turn is running. A finished turn held for its first audio is not. */
    @get:Synchronized
    val isOpen: Boolean get() = turn?.finished == false

    /**
     * Start a turn. A turn still open is closed as not ok first.
     *
     * Arguments:
     *     mode: How the owner invoked this turn.
     */
    @Synchronized
    fun begin(mode: TurnMode) {
        turn?.let { emit(it, forceFailed = !it.finished) }
        val next = Turn(mode)
        next.stamps[TurnStage.WAKE.ordinal] = clock()
        turn = next
    }

    /**
     * Stamp [stage] on the open turn. The first stamp of a stage wins. A stage with no open turn
     * is ignored; [TurnStage.FIRST_AUDIO] on a finished turn records it.
     *
     * Arguments:
     *     stage: The moment that was just reached.
     */
    @Synchronized
    fun mark(stage: TurnStage) {
        val current = turn ?: return
        if (!current.has(stage)) current.stamps[stage.ordinal] = clock()
        if (stage == TurnStage.FIRST_AUDIO && current.finished) emitAndClear(current)
    }

    /**
     * End the open turn. A failed turn and a typed turn are recorded now; a successful voice turn
     * waits for first audio or [settle].
     *
     * Arguments:
     *     servedBy: [ServedBy.ON_DEVICE] only when the on-device fallback answered.
     *     ok: Whether the reply completed.
     *     failure: The class of failure when not ok, from [LinkFailureMapper].
     */
    @Synchronized
    fun finish(
        servedBy: ServedBy,
        ok: Boolean,
        failure: LinkFailure?,
    ) {
        val current = turn ?: return
        if (current.finished) return
        current.servedBy = servedBy
        current.ok = ok
        current.failure = failure
        current.finished = true
        val awaitingAudio = ok && current.mode != TurnMode.TYPED && !current.has(TurnStage.FIRST_AUDIO)
        if (!awaitingAudio) emitAndClear(current)
    }

    /** Record a finished turn that was held for first audio and will never get any. */
    @Synchronized
    fun settle() {
        val current = turn ?: return
        if (current.finished) emitAndClear(current)
    }

    /**
     * Drop the open turn when it never produced a transcript (the mic closed on silence, the owner
     * left). A turn that was sent is kept.
     */
    @Synchronized
    fun discardUnsent() {
        val current = turn ?: return
        if (!current.has(TurnStage.FINAL_TRANSCRIPT) && current.mode != TurnMode.TYPED) turn = null
    }

    private fun emitAndClear(current: Turn) {
        turn = null
        emit(current, forceFailed = false)
    }

    private fun emit(
        current: Turn,
        forceFailed: Boolean,
    ) {
        val ok = current.ok && !forceFailed
        log.record(
            TurnEvent(
                atMillis = clock(),
                mode = current.mode,
                servedBy = current.servedBy,
                ok = ok,
                failure = if (ok) null else current.failure,
                wakeToMicOpenMillis = current.gap(TurnStage.WAKE, TurnStage.MIC_OPEN),
                speechEndToTranscriptMillis = current.gap(TurnStage.SPEECH_END, TurnStage.FINAL_TRANSCRIPT),
                transcriptToFirstByteMillis = current.gap(TurnStage.FINAL_TRANSCRIPT, TurnStage.FIRST_BYTE),
                firstByteToFirstAudioMillis = current.gap(TurnStage.FIRST_BYTE, TurnStage.FIRST_AUDIO),
            ),
        )
    }

    private companion object {
        const val UNSET = -1L
    }
}
