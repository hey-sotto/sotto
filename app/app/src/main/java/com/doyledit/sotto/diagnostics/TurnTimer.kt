// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.diagnostics

import com.doyledit.sotto.voice.macstt.MacSttOutcome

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
 *     wallClock: Epoch milliseconds, for the event's time only.
 *     monotonicClock: Milliseconds that never step (`SystemClock.elapsedRealtime`), for every stage
 *         stamp, so a network or manual time correction mid-turn cannot corrupt a duration.
 */
@Suppress("TooManyFunctions") // one stamp method per stage, plus the content-free mac_stt note
class TurnTimer(
    private val log: DiagnosticsLog,
    private val wallClock: () -> Long,
    private val monotonicClock: () -> Long,
) {
    private class Turn(
        val mode: TurnMode,
        val clearsAtBegin: Long,
    ) {
        val stamps = LongArray(TurnStage.entries.size) { UNSET }
        var servedBy = ServedBy.MAC
        var ok = true
        var failure: LinkFailure? = null
        var macStt: MacSttOutcome? = null
        var macSttWaitMillis: Long? = null
        var macSttResponseMillis: Long? = null
        var finished = false

        fun has(stage: TurnStage) = stamps[stage.ordinal] != UNSET

        fun gap(
            from: TurnStage,
            to: TurnStage,
        ): Long? = if (has(from) && has(to)) (stamps[to.ordinal] - stamps[from.ordinal]).coerceAtLeast(0) else null
    }

    private var turn: Turn? = null

    /** Counts turns begun. A stream captures it so its late events cannot touch a newer turn. */
    @Volatile var serial: Long = 0L
        private set

    /** Whether a turn is running. A finished turn held for its first audio is not. */
    @get:Synchronized
    val isOpen: Boolean get() = turn?.finished == false

    /**
     * Whether a voice turn is running that has not yet produced a transcript. The voice loop
     * reuses such a turn when the mic restarts, but starts a new one once an utterance was sent.
     */
    @get:Synchronized
    val isAwaitingSpeech: Boolean
        get() = turn?.let { !it.finished && it.mode != TurnMode.TYPED && !it.has(TurnStage.FINAL_TRANSCRIPT) } == true

    /**
     * Start a turn. A turn still open is closed as not ok first.
     *
     * Arguments:
     *     mode: How the owner invoked this turn.
     */
    @Synchronized
    fun begin(mode: TurnMode) {
        turn?.let { emit(it, forceFailed = !it.finished) }
        val next = Turn(mode, log.clears)
        serial++
        next.stamps[TurnStage.WAKE.ordinal] = monotonicClock()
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
        if (!current.has(stage)) current.stamps[stage.ordinal] = monotonicClock()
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

    /**
     * Record how the Mac's transcript fared for the open turn: a fixed outcome word and two
     * integer timings, never text. The first note of a turn wins.
     *
     * Arguments:
     *     outcome: The `mac_stt` word.
     *     waitMillis: How long the phone waited after closing the body, or null when it did not.
     *     responseMillis: The Mac's own response latency, or null.
     */
    @Synchronized
    fun noteMacStt(
        outcome: MacSttOutcome,
        waitMillis: Long?,
        responseMillis: Long?,
    ) {
        val current = turn?.takeIf { !it.finished && it.macStt == null } ?: return
        current.macStt = outcome
        current.macSttWaitMillis = waitMillis
        current.macSttResponseMillis = responseMillis
    }

    /**
     * [mark] for the turn with [serial]; ignored once a newer turn has begun.
     *
     * Arguments:
     *     serial: The [serial] the caller captured when its turn began.
     *     stage: The moment that was just reached.
     */
    @Synchronized
    fun markFor(
        serial: Long,
        stage: TurnStage,
    ) {
        if (serial == this.serial) mark(stage)
    }

    /**
     * [finish] for the turn with [serial]; ignored once a newer turn has begun.
     *
     * Arguments:
     *     serial: The [serial] the caller captured when its turn began.
     *     servedBy: [ServedBy.ON_DEVICE] only when the on-device fallback answered.
     *     ok: Whether the reply completed.
     *     failure: The class of failure when not ok.
     */
    @Synchronized
    fun finishFor(
        serial: Long,
        servedBy: ServedBy,
        ok: Boolean,
        failure: LinkFailure?,
    ) {
        if (serial == this.serial) finish(servedBy, ok, failure)
    }

    /**
     * End the open turn because its stream was cut off (a chat or project switch, a cleared
     * ViewModel). An unsent voice turn is left alone: it was never a reply, and [discardUnsent]
     * decides what the log keeps of it.
     *
     * Arguments:
     *     servedBy: What was answering the turn.
     */
    @Synchronized
    fun abandon(servedBy: ServedBy) {
        val current = turn ?: return
        val unsent = current.mode != TurnMode.TYPED && !current.has(TurnStage.FINAL_TRANSCRIPT)
        if (!unsent) finish(servedBy, ok = false, failure = null)
    }

    /** Record a finished turn that was held for first audio and will never get any. */
    @Synchronized
    fun settle() {
        val current = turn ?: return
        if (current.finished) emitAndClear(current)
    }

    /**
     * End a voice turn that never produced a transcript (the mic closed, the owner left). A turn
     * whose mic opened was silence, so it is dropped. A turn whose mic never opened is a
     * reliability failure (the hand-off failed, the recognizer never started), so it is recorded
     * as not ok with [LinkFailure.OTHER], unless it is under a second old (the mic may still be
     * opening). A turn that was sent is kept.
     */
    @Synchronized
    fun discardUnsent() {
        val current = turn ?: return
        val unsent = !current.finished && !current.has(TurnStage.FINAL_TRANSCRIPT) && current.mode != TurnMode.TYPED
        if (!unsent) return
        // A mic that is still opening (a quick tap, a mute inside the start-up gap) is not a failure.
        val openingStill = monotonicClock() - current.stamps[TurnStage.WAKE.ordinal] < MIC_OPEN_GRACE_MILLIS
        if (current.has(TurnStage.MIC_OPEN) || openingStill) {
            turn = null
        } else {
            current.ok = false
            current.failure = LinkFailure.OTHER
            current.finished = true
            emitAndClear(current)
        }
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
        // Refused when the log was cleared (Erase everything or Clear log) while this turn ran: it
        // describes activity the owner erased. The check and the write are one step in the log.
        log.recordUnlessCleared(
            TurnEvent(
                atMillis = wallClock(),
                mode = current.mode,
                servedBy = current.servedBy,
                ok = ok,
                failure = if (ok) null else current.failure,
                wakeToMicOpenMillis = current.gap(TurnStage.WAKE, TurnStage.MIC_OPEN),
                speechEndToTranscriptMillis = current.gap(TurnStage.SPEECH_END, TurnStage.FINAL_TRANSCRIPT),
                transcriptToFirstByteMillis = current.gap(TurnStage.FINAL_TRANSCRIPT, TurnStage.FIRST_BYTE),
                firstByteToFirstAudioMillis = current.gap(TurnStage.FIRST_BYTE, TurnStage.FIRST_AUDIO),
                macStt = current.macStt,
                macSttWaitMillis = current.macSttWaitMillis,
                macSttResponseMillis = current.macSttResponseMillis,
            ),
            current.clearsAtBegin,
        )
    }

    private companion object {
        const val UNSET = -1L
        const val MIC_OPEN_GRACE_MILLIS = 1_000L
    }
}
