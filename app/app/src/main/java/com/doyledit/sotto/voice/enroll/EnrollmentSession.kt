// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.voice.enroll

import android.content.Context
import android.util.Log
import com.doyledit.sotto.voice.MicrophoneFrameSource
import com.doyledit.sotto.voice.WakeWord
import com.doyledit.sotto.voice.oww.EnrollmentPeakCollector
import com.doyledit.sotto.voice.oww.OpenWakeWordEngine
import com.doyledit.sotto.voice.oww.OwwDetector
import com.doyledit.sotto.voice.oww.TfliteOwwRuntime
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.NonCancellable
import kotlinx.coroutines.cancelAndJoin
import kotlinx.coroutines.channels.Channel
import kotlinx.coroutines.channels.SendChannel
import kotlinx.coroutines.coroutineScope
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.flow
import kotlinx.coroutines.flow.flowOn
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext

/** One thing that happened during an enrollment capture (issue #390). */
sealed interface EnrollmentSignal {
    /**
     * A per-hop wake score (every 80 ms), for the live graph.
     *
     * Arguments:
     *     score: the wake probability for this hop, in [0, 1].
     *     currentPeak: the peak of the utterance in progress, or 0 when between utterances.
     *     active: whether a spoken utterance is in progress right now.
     */
    data class Score(
        val score: Float,
        val currentPeak: Float,
        val active: Boolean,
    ) : EnrollmentSignal

    /**
     * A captured "Hey Sotto" utterance closed (its score peaked above the capture floor). Emitted
     * the instant the utterance ends, so the flash and progress are immediate; its voiceprint
     * follows in an [Embedded] once computed off the capture loop.
     *
     * Arguments:
     *     peak: the utterance's peak confidence, fed to the threshold calibration.
     */
    data class Captured(val peak: Float) : EnrollmentSignal

    /**
     * The speaker embeddings for the most recently [Captured] utterance, one per Captured and in
     * the same order: the clean capture plus a couple of augmented variants. Empty when no speaker
     * model is staged (voice match is unavailable on this build).
     *
     * Arguments:
     *     embeddings: the utterance's voiceprint vectors, or empty.
     */
    data class Embedded(val embeddings: List<FloatArray>) : EnrollmentSignal

    /**
     * Capture could not run (no model, or the microphone failed).
     *
     * Arguments:
     *     reason: a short human-readable cause.
     */
    data class Failed(val reason: String) : EnrollmentSignal
}

/**
 * A single wake-word enrollment capture: the owner saying "Hey Sotto" a handful of times, turned
 * into a stream of [EnrollmentSignal]s (live scores, and one [EnrollmentSignal.Captured] per
 * utterance). A seam so the enrollment ViewModel is driven by a fake in unit tests, with the real
 * microphone and models behind [MicEnrollmentSession].
 */
fun interface EnrollmentSession {
    /**
     * A cold flow that runs capture while it is collected and releases the microphone and models
     * when the collection is cancelled. The wake window has no natural end, so the collector stops
     * it (the ViewModel cancels once it has enough utterances).
     */
    fun run(): Flow<EnrollmentSignal>
}

/**
 * The on-device [EnrollmentSession]: it stands the always-listening wake loop down (the
 * microphone is exclusive, exactly as voice mode and dictation do via the wake handoff), opens
 * its own capture, and runs a fresh openWakeWord engine over it so the graph and the calibration
 * see the same per-hop scores the live wake word would. Each captured utterance's trailing audio
 * is also embedded for the optional voiceprint, from the same window its score peaked on. On
 * completion (cancellation) the always-on loop is resumed.
 *
 * Arguments:
 *     context: Any context; the application context is retained.
 *     embedderFactory: Builds the speaker embedder, or null when no model is staged. Injected so
 *         the wiring is swappable and the default reads the bundled model.
 */
class MicEnrollmentSession(
    context: Context,
    private val embedderFactory: (Context) -> SpeakerEmbedder? = { SpeakerEmbedder.fromAssetsOrNull(it.assets) },
) : EnrollmentSession {
    private val appContext = context.applicationContext
    private val augmenter = EnrollmentAugmenter()

    override fun run(): Flow<EnrollmentSignal> =
        flow {
            val signals = Channel<EnrollmentSignal>(Channel.UNLIMITED)
            val embedRequests = Channel<EmbedRequest>(Channel.UNLIMITED)
            val collector = EnrollmentPeakCollector()
            val ring = RawAudioRing(WINDOW_SAMPLES)
            val embedder = embedderFactory(appContext)
            val engine = buildEngine { score -> onScore(score, collector, ring, signals, embedRequests) }
            if (engine == null) {
                emit(EnrollmentSignal.Failed(MODEL_ERROR))
                embedder?.release()
                return@flow
            }
            coroutineScope {
                // Embedding a captured utterance is three TFLite runs (~a second on device). Done
                // inline in the capture loop it would stall frame collection, freezing the live
                // graph until it finished (the "line stops for a second, then flashes" symptom). So
                // it rides its own coroutine on a separate pool: the capture loop keeps pulling
                // frames and emitting scores while the voiceprint computes. One consumer serializes
                // access to the embedder (a TFLite interpreter is not thread-safe).
                val embedJob =
                    launch(Dispatchers.IO) {
                        for (request in embedRequests) {
                            signals.trySend(EnrollmentSignal.Embedded(embedSet(embedder, request.window)))
                        }
                    }
                val capture = launch(Dispatchers.Default) { capture(engine, ring, signals) }
                try {
                    for (signal in signals) emit(signal)
                } finally {
                    // Cleanup must complete even though the collector cancels us to end capture, so
                    // it is non-cancellable: a suspend point (the embed join) in a cancelled
                    // coroutine would otherwise throw and skip releasing the model and, worse,
                    // resuming the always-on wake loop.
                    withContext(NonCancellable) {
                        // Join, not just cancel: the capture loop's ring.append/engine.accept has no
                        // suspension point, so a bare cancel can leave engine.accept running when
                        // engine.close() fires (native TFLite run/close race), and can resume the
                        // always-on loop before this session's recorder is released (mic double-open).
                        capture.cancelAndJoin()
                        embedRequests.close()
                        embedJob.join() // let an in-flight embed finish before the model is released
                        engine.close()
                        embedder?.release()
                        // Let the always-on loop take the microphone back if it was running.
                        WakeWord.getInstance(appContext).listener.resume()
                    }
                }
            }
        }.flowOn(Dispatchers.Default)

    private fun buildEngine(onScore: (Float) -> Unit): OpenWakeWordEngine? =
        runCatching {
            OpenWakeWordEngine(
                runtime = TfliteOwwRuntime.fromAssets(appContext.assets),
                // The detector is unused here (the collector decides utterance boundaries), but a
                // real one keeps the engine honest; a zero threshold never gates a score.
                detector = OwwDetector(threshold = 0f),
                onScore = onScore,
            )
        }.getOrElse {
            Log.e(TAG, "enrollment engine failed to load", it)
            null
        }

    // Each 80 ms hop plots on the graph (a Score) and folds into the utterance clustering. When an
    // utterance closes, the trailing audio is snapshotted here (cheap, on the capture thread) and
    // handed to the embed coroutine; the Captured signal follows once its voiceprint is computed.
    private fun onScore(
        score: Float,
        collector: EnrollmentPeakCollector,
        ring: RawAudioRing,
        signals: SendChannel<EnrollmentSignal>,
        embedRequests: SendChannel<EmbedRequest>,
    ) {
        val captured = collector.onScore(score)
        signals.trySend(EnrollmentSignal.Score(score, collector.currentPeak, collector.active))
        if (captured != null) {
            // Flash now (cheap, on this thread); the voiceprint is embedded off the loop and
            // arrives as an Embedded so the graph never stalls waiting on it.
            signals.trySend(EnrollmentSignal.Captured(captured))
            embedRequests.trySend(EmbedRequest(ring.snapshot()))
        }
    }

    // The set for one utterance: the clean capture plus a couple of cheap augmented variants (a
    // noisy, reverberant room), so the enrolled set matches the owner in more conditions. Empty
    // when no speaker model is staged; only augmented once the clean embedding actually computed.
    private fun embedSet(
        embedder: SpeakerEmbedder?,
        window: FloatArray,
    ): List<FloatArray> {
        val active = embedder ?: return emptyList()
        val set = mutableListOf<FloatArray>()
        embed(active, window)?.let { clean ->
            set += clean
            repeat(ENROLL_VARIANTS) { embed(active, augmenter.augment(window))?.let(set::add) }
        }
        return set
    }

    private fun embed(
        embedder: SpeakerEmbedder,
        audio: FloatArray,
    ): FloatArray? = runCatching { embedder.embed(audio) }.getOrNull()?.takeIf { it.isNotEmpty() }

    private suspend fun capture(
        engine: OpenWakeWordEngine,
        ring: RawAudioRing,
        signals: SendChannel<EnrollmentSignal>,
    ) {
        // Release the always-on loop first: only one part of the app may hold the microphone.
        WakeWord.getInstance(appContext).listener.pauseAndAwait()
        runCatching {
            MicrophoneFrameSource().frames().collect { frame ->
                ring.append(frame)
                engine.accept(frame)
            }
        }.onFailure { error ->
            Log.e(TAG, "enrollment capture failed", error)
            signals.trySend(EnrollmentSignal.Failed(error.message ?: CAPTURE_ERROR))
            signals.close()
        }
    }

    /** A captured utterance's trailing audio, whose voiceprint is embedded off the capture loop. */
    private class EmbedRequest(val window: FloatArray)

    private companion object {
        const val TAG = "SottoEnroll"
        const val MODEL_ERROR = "The wake-word model could not load."
        const val CAPTURE_ERROR = "The microphone could not be opened."

        /** The trailing audio kept per utterance for the voiceprint: 1.5 s at 16 kHz. */
        const val WINDOW_SAMPLES = 24_000

        /** Augmented variants embedded per utterance, alongside the clean capture (#390). Two
         * keeps the set robust without dragging it off the owner's own voice. */
        const val ENROLL_VARIANTS = 2
    }
}
