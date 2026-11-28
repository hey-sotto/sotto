// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.voice

import android.util.Log
import com.doyledit.sotto.tools.ConfirmationRequest
import com.doyledit.sotto.tools.VoiceConfirmer
import com.doyledit.sotto.tools.control.Decision
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineStart
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.async
import kotlinx.coroutines.coroutineScope
import kotlinx.coroutines.currentCoroutineContext
import kotlinx.coroutines.delay
import kotlinx.coroutines.ensureActive
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import kotlinx.coroutines.withContext
import kotlinx.coroutines.withTimeoutOrNull
import java.util.concurrent.atomic.AtomicLong
import kotlin.coroutines.CoroutineContext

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
     * Listen until the owner finishes one utterance, calling [onMicHot] once the microphone is
     * actually capturing (the moment the earcon belongs to), not when listening was requested.
     *
     * Returns:
     *     The final transcript, or null when the recognizer ended with nothing heard. Throws when
     *     the recognizer fails. A caller that stops waiting cancels the call, which must close the
     *     microphone.
     */
    suspend fun listen(onMicHot: () -> Unit): String?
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

/** Speaks a question on the device's voice and suspends until it has played (the [OnDeviceTts] seam). */
fun interface SpeechEngine {
    /**
     * Speak [text] and suspend until heard; throws when it cannot.
     *
     * Arguments:
     *     text: The words to speak.
     *     speakerId: The voice.
     *     speed: The pace.
     */
    suspend fun speakAndAwait(
        text: String,
        speakerId: Int,
        speed: Float,
    )
}

/** The device recognizer as a confirmation drives it (the [OnDeviceDictation] seam). */
interface DictationEngine {
    /** Live dictation state. */
    val state: StateFlow<DictationState>

    /**
     * Begin a capture; hands-free finalizes on the speaker's pause.
     *
     * Arguments:
     *     handsFree: Finalize on the speaker's pause rather than on an explicit stop.
     *     contactBias: Bias the capture toward commands and contact names (issue #450). A capture
     *         that only wants a yes or no passes false, so it never reads the contact book.
     */
    fun start(
        handsFree: Boolean = false,
        contactBias: Boolean = true,
    )

    /** Finish the capture and publish its transcript; a no-op for an engine with no manual stop. */
    fun stop() {}

    /** Signal the capture to stop and drop its transcript; the recorder closes later. */
    fun cancel()

    /** Suspend until the recorder of a cancelled capture has actually closed. */
    suspend fun awaitReleased()
}

/** Signals that must stop a live question at once (the screen going off, the phone locking). */
fun interface QuestionInterrupts {
    /**
     * Start watching for an interrupt while a question is live.
     *
     * Returns:
     *     A handle that stops watching when closed.
     */
    fun watch(onInterrupt: () -> Unit): AutoCloseable

    companion object {
        /** Nothing interrupts a question. */
        val None: QuestionInterrupts = QuestionInterrupts { AutoCloseable {} }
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
 * listens for up to [LISTEN_TIMEOUT_MS], and plays the listening earcon the moment the mic is hot.
 * A plain yes approves and anything negative denies ([SpokenConfirmation.classify]); an unclear
 * answer is asked once more ([SpokenConfirmation.reask]), and a second unclear answer denies.
 * Silence, a recognizer error, a voice that cannot speak, and [close] (the overlay or voice mode
 * going away mid-question) all deny, so nothing runs without a clear yes. The whole exchange is at
 * most two listens, well inside the phone's 120 s budget.
 *
 * Whether the surface may ask out loud at all is [mayAsk]: only for a turn the owner spoke on this
 * surface, while it is on screen, unmuted, and the phone is unlocked ([VoiceSurfaceGate]). It is
 * checked when the request arrives ([canAsk]), before each question is spoken (the read-back and
 * the re-ask), after it has played (just before the mic opens), and again once the answer is in,
 * before a yes can count.
 * When it fails, or [withdraw] is called (the owner muted mid-question, or [interrupts] fired
 * because the screen went off), [ask] returns null and the request goes to the card and its tray
 * alert, which needs an unlock to act on.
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
 *     mayAsk: Whether the surface may ask this request out loud right now.
 *     interrupts: Signals that stop a live question at once, handing it to the card.
 */
class VoiceConfirmationSession(
    private val tts: ConfirmationSpeech,
    private val dictation: ConfirmationDictation,
    private val earcon: ConfirmationEarcon,
    private val clock: ConfirmationClock = ConfirmationClock.Coroutines,
    private val mayAsk: (ConfirmationRequest) -> Boolean = { true },
    private val interrupts: QuestionInterrupts = QuestionInterrupts.None,
) : VoiceConfirmer {
    private val mutex = Mutex()
    private val _state = MutableStateFlow(ConfirmationVoiceState.IDLE)

    /** Whether the session is speaking a question, listening for its answer, or idle. */
    val state: StateFlow<ConfirmationVoiceState> = _state.asStateFlow()

    @Volatile private var closed = false

    @Volatile private var inFlight: Job? = null

    // Bumped by every withdraw, so a withdraw that lands before the question is published as in
    // flight (and so finds nothing to cancel) is still seen when it is.
    private val withdrawals = AtomicLong()

    override fun canAsk(request: ConfirmationRequest): Boolean = !closed && mayAsk(request)

    override suspend fun ask(request: ConfirmationRequest): Decision? {
        // Read before waiting on the lock, so a withdraw (a mute, the screen going off) while this
        // request queues behind another question also sends it to the card.
        val epoch = withdrawals.get()
        return mutex.withLock {
            when {
                closed -> Decision.DENIED
                !mayAsk(request) -> null
                else -> converseInterruptibly(request, epoch)
            }
        }
    }

    /**
     * Stop the question being asked and hand it to the card (the owner muted, or the surface
     * went out of view). The mic and the voice stop with it; later questions are asked again
     * once the surface allows it.
     */
    fun withdraw() {
        withdrawals.incrementAndGet()
        inFlight?.cancel()
    }

    /**
     * The voice surface is going away: deny the question being asked, stop its speech and mic,
     * and deny anything asked afterwards.
     */
    fun close() {
        closed = true
        inFlight?.cancel()
    }

    /**
     * Run the conversation as its own job, so [withdraw], [close], and an interrupt (the screen
     * going off) can stop it. The job is published before it starts, then a withdraw or close
     * that landed since [ask] checked the surface cancels it before anything is spoken.
     */
    @Suppress("TooGenericExceptionCaught")
    private suspend fun converseInterruptibly(
        request: ConfirmationRequest,
        epoch: Long,
    ): Decision? {
        var watch: AutoCloseable? = null
        return try {
            // A question that cannot be interrupted (the receiver would not register) is not asked.
            watch =
                try {
                    interrupts.watch { withdraw() }
                } catch (failure: Exception) {
                    Log.w(TAG, "could not watch for interrupts; using the card", failure)
                    return null
                }
            coroutineScope {
                val conversation = async(start = CoroutineStart.LAZY) { converse(request) }
                inFlight = conversation
                if (closed || withdrawals.get() != epoch) conversation.cancel() else conversation.start()
                try {
                    conversation.await()
                } catch (cancelled: CancellationException) {
                    // Our own caller being cancelled (the 120 s budget, a barge-in) propagates;
                    // the session stopping the question denies it when closed, else hands it back.
                    currentCoroutineContext().ensureActive()
                    Log.i(TAG, "question stopped (closed=$closed): ${cancelled.message}")
                    if (closed) Decision.DENIED else null
                }
            }
        } finally {
            runCatching { watch?.close() }
            inFlight = null
            _state.value = ConfirmationVoiceState.IDLE
        }
    }

    /** The read-back, then at most one re-ask; null hands the request to the card. */
    private suspend fun converse(request: ConfirmationRequest): Decision? {
        val first = askOnce(request, request.readBack)
        val answer =
            if (first == SpokenAnswer.UNCLEAR) askOnce(request, SpokenConfirmation.reask(request.tool)) else first
        return when (answer) {
            null -> null
            SpokenAnswer.YES -> Decision.APPROVED
            else -> Decision.DENIED
        }
    }

    /**
     * Speak [question] and hear the answer. A surface that may no longer ask before the question
     * is spoken returns null for the card without saying anything: a phone that locked during the
     * first listen (there is no broadcast for that) must not say the re-ask aloud. A question
     * nobody heard is a no. A surface that may no longer ask once the question has played returns
     * null too. Once the answer is in, only a yes is checked again: a phone that locked (or a
     * surface that left the screen) during the listen turns a yes into the card, while a no
     * stands, since denying needs no unlock.
     */
    private suspend fun askOnce(
        request: ConfirmationRequest,
        question: String,
    ): SpokenAnswer? =
        when {
            !mayAsk(request) -> null
            !speak(question) -> SpokenAnswer.NO
            !mayAsk(request) -> null
            else -> {
                val answer = listen()?.let(SpokenConfirmation::classify) ?: SpokenAnswer.NO
                if (answer == SpokenAnswer.YES && !mayAsk(request)) null else answer
            }
        }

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
        return try {
            clock.within(LISTEN_TIMEOUT_MS) { dictation.listen(earcon::play) }?.takeIf(String::isNotBlank)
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

        /** How long after a question has drained before the mic opens. */
        const val MIC_GUARD_MS: Long = 300L

        private const val TAG = "SottoVoiceConfirm"

        /**
         * A session over the on-device engines the voice surface already holds. The engines are
         * driven on the main thread, where the voice loop drives them too, since neither engine
         * guards its session state against two threads (the controller asks from the tool loop's
         * background scope).
         *
         * Any capture already running is cancelled and its recorder awaited before the question
         * is spoken and again before the answer is listened for. A capture left live (hands-free
         * voice mode sitting in Listening) would otherwise hear the phone's own "... Send it?",
         * and [OnDeviceDictation.start] does not begin a new capture while one runs, so that echo
         * would come back as the answer.
         *
         * Arguments:
         *     tts: The surface's Kokoro voice.
         *     dictation: The surface's recognizer.
         *     speakerId: The owner's chosen voice, read when the question is spoken.
         *     speed: The owner's chosen pace, read when the question is spoken.
         *     earcon: The chime played once the mic is hot.
         *     mayAsk: Whether the surface may ask out loud right now ([VoiceSurfaceGate]).
         *     engineContext: Where the engines are driven; the main thread in the app.
         *     micGuard: The pause after a question drains before the mic opens, [MIC_GUARD_MS].
         *     interrupts: Signals that stop a live question (screen off), handing it to the card.
         */
        @Suppress("LongParameterList") // the engine seams; three of seven are defaulted
        fun onDevice(
            tts: SpeechEngine,
            dictation: DictationEngine,
            speakerId: () -> Int,
            speed: () -> Float,
            earcon: ConfirmationEarcon = ConfirmationEarcon { VoiceEarcon.playListening() },
            mayAsk: (ConfirmationRequest) -> Boolean = { true },
            engineContext: CoroutineContext = Dispatchers.Main.immediate,
            micGuard: suspend () -> Unit = { delay(MIC_GUARD_MS) },
            interrupts: QuestionInterrupts = QuestionInterrupts.None,
        ): VoiceConfirmationSession =
            VoiceConfirmationSession(
                tts = { text ->
                    withContext(engineContext) {
                        dictation.release()
                        tts.speakAndAwait(text, speakerId(), speed())
                    }
                    // Playback has drained, but the audio path (a Bluetooth headset especially)
                    // can still be sounding the tail; give it a beat before any mic opens.
                    micGuard()
                },
                dictation = { onMicHot -> withContext(engineContext) { dictation.listenOnce(onMicHot) } },
                earcon = earcon,
                mayAsk = mayAsk,
                interrupts = interrupts,
            )
    }
}

/** Stop any capture and wait until its recorder has closed, so nothing it heard can land. */
private suspend fun DictationEngine.release() {
    cancel()
    awaitReleased()
}

/**
 * Capture one fresh hands-free utterance (finalized on the speaker's pause) and return its text,
 * or null when it ended with nothing heard. Any capture already running is released first, since
 * [DictationEngine.start] would otherwise adopt it. [onMicHot] runs once the mic is capturing. A
 * recognizer error throws. The mic is released however this ends, including when the caller stops
 * waiting.
 */
private suspend fun DictationEngine.listenOnce(onMicHot: () -> Unit): String? {
    release()
    // A yes or no needs no contact names, so this capture skips the contact book (issue #450).
    start(handsFree = true, contactBias = false)
    try {
        var hot = false
        val settled =
            state.first { now ->
                if (now.capturing && !hot) {
                    hot = true
                    onMicHot()
                }
                !now.isListening || now.finalText != null || now.error != null
            }
        settled.error?.let(::error)
        return settled.finalText
    } finally {
        cancel()
    }
}
