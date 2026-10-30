// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.voice

import android.util.Log
import com.doyledit.sotto.tools.ConfirmationRequest
import com.doyledit.sotto.tools.VoiceConfirmer
import com.doyledit.sotto.tools.control.Decision
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.async
import kotlinx.coroutines.coroutineScope
import kotlinx.coroutines.currentCoroutineContext
import kotlinx.coroutines.ensureActive
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import kotlinx.coroutines.withContext
import kotlinx.coroutines.withTimeoutOrNull

/** Speaks a confirmation's words and returns once they have played. Throws when it cannot. */
fun interface ConfirmationSpeech {
    /**
     * Speak [text] and suspend until it has been heard.
     *
     * Arguments:
     *     text: The read-back or the re-ask.
     */
    suspend fun say(text: String)
}

/** Opens the microphone for one spoken answer. */
fun interface ConfirmationDictation {
    /**
     * Listen until the owner finishes one utterance.
     *
     * Returns:
     *     The final transcript, or null when the recognizer ended with nothing heard. Throws when
     *     the recognizer fails. A caller that stops waiting cancels the call, which must close the
     *     microphone.
     */
    suspend fun listen(): String?
}

/** The "you can talk now" chime played as the microphone opens ([VoiceEarcon]). */
fun interface ConfirmationEarcon {
    /** Play the chime; best effort, never throws. */
    fun play()
}

/** Bounds a listen in time, so a test can run the 8 s window on virtual time. */
interface ConfirmationClock {
    /**
     * Run [block], giving up after [millis].
     *
     * Returns:
     *     The block's result, or null when the time ran out first.
     */
    suspend fun <T> within(
        millis: Long,
        block: suspend () -> T,
    ): T?

    /** The coroutine clock: real time in the app, virtual time under `runTest`. */
    object Coroutines : ConfirmationClock {
        override suspend fun <T> within(
            millis: Long,
            block: suspend () -> T,
        ): T? = withTimeoutOrNull(millis) { block() }
    }
}

/** Where a spoken confirmation is, so the voice surface can show it and stand its own loop down. */
enum class ConfirmationVoiceState { IDLE, SPEAKING, LISTENING }

/**
 * Confirms a high-risk tool out loud while the owner is talking to Sotto (docs/specs/tools.md
 * section 3.4, spoken confirmation): "if I say 'hey sotto, text mom that I'm on my way home',
 * I'll have to tap a pop-up on my phone? that defeats the whole purpose".
 *
 * [ask] speaks the request's read-back ("Text Mom's mobile: I'm on my way home. Send it?"),
 * plays the listening earcon, and listens for up to [LISTEN_TIMEOUT_MS]. A yes approves and a no
 * denies ([SpokenConfirmation.classify]); an unclear answer is asked once more with [REASK], and a
 * second unclear answer denies. Silence, a recognizer error, a voice that cannot speak, and
 * [close] (the overlay or voice mode going away mid-question) all deny, so nothing runs without a
 * clear yes. The whole exchange is at most two listens, well inside the phone's 120 s budget.
 *
 * The loop stays half-duplex: the mic opens only after the question has played. [state] says
 * which half is live, so the voice surface shows it and keeps its own listening and speaking off
 * while the question owns the engines. Asks are serialized, so two confirmations arriving at once
 * are asked one after the other.
 *
 * Arguments:
 *     tts: Speaks the read-back and the re-ask.
 *     dictation: Listens for one answer.
 *     earcon: The chime played as the mic opens.
 *     clock: Bounds each listen; the coroutine clock by default.
 */
class VoiceConfirmationSession(
    private val tts: ConfirmationSpeech,
    private val dictation: ConfirmationDictation,
    private val earcon: ConfirmationEarcon,
    private val clock: ConfirmationClock = ConfirmationClock.Coroutines,
) : VoiceConfirmer {
    private val mutex = Mutex()
    private val _state = MutableStateFlow(ConfirmationVoiceState.IDLE)

    /** Whether the session is speaking a question, listening for its answer, or idle. */
    val state: StateFlow<ConfirmationVoiceState> = _state.asStateFlow()

    @Volatile private var closed = false

    @Volatile private var inFlight: Job? = null

    override suspend fun ask(request: ConfirmationRequest): Decision =
        mutex.withLock {
            if (closed) return@withLock Decision.DENIED
            try {
                coroutineScope {
                    val conversation = async { converse(request) }
                    inFlight = conversation
                    // A close that landed between the check above and publishing the job.
                    if (closed) conversation.cancel()
                    try {
                        conversation.await()
                    } catch (cancelled: CancellationException) {
                        // Our own caller being cancelled (the 120 s budget, a barge-in) propagates;
                        // only the session closing under the question turns into a no.
                        currentCoroutineContext().ensureActive()
                        Log.i(TAG, "voice surface closed mid-question; denying (${cancelled.message})")
                        Decision.DENIED
                    }
                }
            } finally {
                inFlight = null
                _state.value = ConfirmationVoiceState.IDLE
            }
        }

    /**
     * The voice surface is going away: deny the question being asked, stop its speech and mic,
     * and deny anything asked afterwards.
     */
    fun close() {
        closed = true
        inFlight?.cancel()
    }

    private suspend fun converse(request: ConfirmationRequest): Decision {
        var answer = if (speak(request.readBack)) hear() else SpokenAnswer.NO
        // One re-ask after an unclear answer; a second unclear answer is a no.
        if (answer == SpokenAnswer.UNCLEAR) {
            answer = if (speak(REASK)) hear() else SpokenAnswer.NO
        }
        return if (answer == SpokenAnswer.YES) Decision.APPROVED else Decision.DENIED
    }

    /** One listen, classified; silence and a recognizer failure count as a no. */
    private suspend fun hear(): SpokenAnswer = listen()?.let(SpokenConfirmation::classify) ?: SpokenAnswer.NO

    /** Speak [text]; false when the voice could not, since an unheard question must not listen. */
    @Suppress("TooGenericExceptionCaught")
    private suspend fun speak(text: String): Boolean {
        _state.value = ConfirmationVoiceState.SPEAKING
        return try {
            tts.say(text)
            true
        } catch (cancelled: CancellationException) {
            throw cancelled
        } catch (failure: Exception) {
            Log.w(TAG, "could not speak the confirmation", failure)
            false
        }
    }

    /** One listen bounded by the window; null for silence or a recognizer failure. */
    @Suppress("TooGenericExceptionCaught")
    private suspend fun listen(): String? {
        _state.value = ConfirmationVoiceState.LISTENING
        earcon.play()
        return try {
            clock.within(LISTEN_TIMEOUT_MS) { dictation.listen() }?.takeIf(String::isNotBlank)
        } catch (cancelled: CancellationException) {
            throw cancelled
        } catch (failure: Exception) {
            Log.w(TAG, "the recognizer failed during a confirmation", failure)
            null
        }
    }

    companion object {
        /** How long one listen waits for an answer before it counts as silence. */
        const val LISTEN_TIMEOUT_MS: Long = 8_000L

        /** The one re-ask after an unclear answer. */
        const val REASK: String = "Sorry, send it or cancel?"

        private const val TAG = "SottoVoiceConfirm"

        /**
         * A session over the on-device engines the voice surface already holds. The engines are
         * driven on the main thread, where the voice loop drives them too, since neither engine
         * guards its session state against two threads (the controller asks from the tool loop's
         * background scope).
         *
         * Arguments:
         *     tts: The surface's Kokoro voice.
         *     dictation: The surface's recognizer.
         *     speakerId: The owner's chosen voice, read when the question is spoken.
         *     speed: The owner's chosen pace, read when the question is spoken.
         */
        fun onDevice(
            tts: OnDeviceTts,
            dictation: OnDeviceDictation,
            speakerId: () -> Int,
            speed: () -> Float,
        ): VoiceConfirmationSession =
            VoiceConfirmationSession(
                tts = { text ->
                    withContext(Dispatchers.Main.immediate) { tts.speakAndAwait(text, speakerId(), speed()) }
                },
                dictation = { withContext(Dispatchers.Main.immediate) { dictation.listenOnce() } },
                earcon = { VoiceEarcon.playListening() },
            )
    }
}

/**
 * Capture one hands-free utterance (finalized on the speaker's pause) and return its text, or
 * null when it ended with nothing heard. A recognizer error throws. The mic is released however
 * this ends, including when the caller stops waiting.
 */
private suspend fun OnDeviceDictation.listenOnce(): String? {
    start(handsFree = true)
    try {
        val settled = state.first { !it.isListening || it.finalText != null || it.error != null }
        settled.error?.let { throw IllegalStateException(it) }
        return settled.finalText
    } finally {
        cancel()
    }
}
