// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.voice

import android.content.Context
import android.content.res.AssetManager
import android.media.AudioFormat
import android.media.AudioRecord
import android.media.MediaRecorder
import android.media.audiofx.AcousticEchoCanceler
import android.util.Log
import com.k2fsa.sherpa.onnx.EndpointConfig
import com.k2fsa.sherpa.onnx.FeatureConfig
import com.k2fsa.sherpa.onnx.OfflinePunctuation
import com.k2fsa.sherpa.onnx.OfflinePunctuationConfig
import com.k2fsa.sherpa.onnx.OfflinePunctuationModelConfig
import com.k2fsa.sherpa.onnx.OnlineModelConfig
import com.k2fsa.sherpa.onnx.OnlinePunctuation
import com.k2fsa.sherpa.onnx.OnlinePunctuationConfig
import com.k2fsa.sherpa.onnx.OnlinePunctuationModelConfig
import com.k2fsa.sherpa.onnx.OnlineRecognizer
import com.k2fsa.sherpa.onnx.OnlineRecognizerConfig
import com.k2fsa.sherpa.onnx.OnlineTransducerModelConfig
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.channels.Channel
import kotlinx.coroutines.channels.ReceiveChannel
import kotlinx.coroutines.channels.SendChannel
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch
import kotlin.math.sqrt

/** Live dictation state: the growing partial text, mic level for the waveform, outcome. */
data class DictationState(
    val isListening: Boolean = false,
    val capturing: Boolean = false,
    val partialText: String = "",
    val level: Float = 0f,
    val finalText: String? = null,
    val error: String? = null,
)

/**
 * On-device streaming speech-to-text via sherpa-onnx, so dictation is fully local
 * (nothing leaves the phone) and works on any Android, including GrapheneOS, which
 * ships no system recognizer. Unlike Vosk's SpeechService, this owns the microphone:
 * it reads raw PCM from an [AudioRecord], feeds float samples to a streaming zipformer
 * [OnlineRecognizer], and computes the RMS amplitude itself so the UI can drive a
 * voice-reactive waveform ([DictationState.level]).
 *
 * The zipformer emits uppercase, unpunctuated text, so a CT-Transformer
 * [OfflinePunctuation] model punctuates each partial live (it places sentence boundaries
 * well). A second, lighter [OnlinePunctuation] truecasing model runs alongside purely to
 * recover proper-noun and acronym capitalization, which is grafted onto the CT-Transformer
 * output ("what time" becomes "What time is it in Tokyo?"). All models are read straight
 * from assets (no unpacking). Partials stream as you speak; on [stop] the recognizer is
 * drained and the final text lands in the composer for review (not auto-sent). [cancel]
 * discards the session.
 */
@Suppress("TooManyFunctions") // one cohesive engine: capture + decode + punctuate + lifecycle
class OnDeviceDictation(
    private val appContext: Context,
) : DictationEngine {
    private val _state = MutableStateFlow(DictationState())
    override val state: StateFlow<DictationState> = _state.asStateFlow()

    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Default)

    @Volatile private var recognizer: OnlineRecognizer? = null

    @Volatile private var punctuation: OfflinePunctuation? = null

    @Volatile private var caser: OnlinePunctuation? = null

    @Volatile private var capturing = false

    @Volatile private var discard = false

    /** Hands-free mode: finalize automatically when the speaker pauses (an endpoint), so
     * voice mode can segment utterances without a manual confirm. */
    @Volatile private var autoEndpoint = false

    @Volatile private var captureJob: Job? = null

    private var startRequested = false

    init {
        // Build the models once, eagerly, off the main thread so the first press is
        // instant rather than blocking on loading the large encoder into ONNX Runtime.
        // Punctuation is best-effort: if it fails, dictation still works (raw text).
        Log.i(TAG, "loading engines…")
        scope.launch {
            recognizer =
                runCatching { buildRecognizer(appContext.assets) }
                    .onFailure { error ->
                        Log.e(TAG, "recognizer load failed", error)
                        _state.update {
                            it.copy(isListening = false, error = "Voice model failed to load")
                        }
                    }.getOrNull()
            punctuation =
                runCatching { buildPunctuation(appContext.assets) }
                    .onFailure { Log.w(TAG, "punctuation load failed", it) }
                    .getOrNull()
            caser =
                runCatching { buildCaser(appContext.assets) }
                    .onFailure { Log.w(TAG, "caser load failed", it) }
                    .getOrNull()
            Log.i(TAG, "engines ready stt=${recognizer != null} punct=${punctuation != null} case=${caser != null}")
            if (recognizer != null && startRequested) beginCapture()
        }
    }

    /**
     * Begin listening. If the model is still loading, capture starts when it lands. In
     * [handsFree] mode the utterance finalizes on its own when the speaker pauses;
     * otherwise it finalizes on [stop] (the composer's confirm).
     */
    override fun start(handsFree: Boolean) {
        startRequested = true
        discard = false
        autoEndpoint = handsFree
        _state.value = DictationState(isListening = true)
        Log.i(TAG, "start(handsFree=$handsFree) recognizerReady=${recognizer != null}")
        if (recognizer != null) beginCapture()
    }

    /** Stop capturing; the recognizer is drained and emits its final result. */
    fun stop() {
        startRequested = false
        capturing = false
    }

    /** Abandon the session and drop any pending transcript (a dismissal or after commit).
     * Clears state at once so a stale transcript cannot leak to the next consumer of the
     * shared engine; the capture loop's discard path also settles on a clean state. */
    override fun cancel() {
        startRequested = false
        discard = true
        capturing = false
        _state.value = DictationState()
    }

    /**
     * Suspend until the capture coroutine has fully unwound and released the [AudioRecord].
     * [stop] and [cancel] only *signal* the loop (they flip `capturing`); the microphone is
     * released later, in the capture loop's `finally`, so [DictationState.capturing] going false
     * does not yet mean the recorder is closed. A caller that must take the exclusive microphone
     * next (the always-on wake listener resuming after the overlay releases it) awaits this so the
     * two recorders never overlap. Returns at once when nothing is capturing.
     */
    override suspend fun awaitReleased() {
        captureJob?.join()
    }

    /** Release the models and cancel the background scope; call when disposed for good. */
    fun close() {
        capturing = false
        // Release the native models only after the capture/decode coroutines have fully
        // stopped: releasing one mid native call (decode/reset) is a use-after-free crash.
        scope.coroutineContext[Job]?.invokeOnCompletion {
            recognizer?.release()
            recognizer = null
            punctuation?.release()
            punctuation = null
            caser?.release()
            caser = null
        }
        scope.cancel()
    }

    private fun beginCapture() {
        if (captureJob?.isActive == true) return
        capturing = true
        captureJob = scope.launch { captureLoop() }
    }

    @Suppress("TooGenericExceptionCaught")
    private suspend fun captureLoop() {
        val recognizer = recognizer ?: return
        var audioRecord: AudioRecord? = null
        var echoCanceler: AcousticEchoCanceler? = null
        try {
            audioRecord = openMicrophone()
            // Suppress the assistant's own voice from the capture so barge-in (the mic runs
            // during playback) is triggered by the user speaking, not by TTS looping back.
            // Best-effort: not every device offers the effect.
            echoCanceler = enableEchoCancellation(audioRecord.audioSessionId)
            audioRecord.startRecording()
            // The microphone is hot now (the model was ready and recording has begun), which is
            // the moment the UI can tell the user "you can talk", distinct from the logical
            // isListening set at start() before the model finished loading.
            _state.update { it.copy(capturing = true) }
            // Read + level metering runs here; the heavy ASR decode runs on its own
            // coroutine fed by this channel, so slow inference never stutters the mic
            // capture or the waveform. A short pause on stop lets the decoder drain.
            val frames = Channel<FloatArray>(Channel.UNLIMITED)
            val decoder = scope.launch { decodeLoop(recognizer, frames) }
            produceFrames(audioRecord, frames)
            decoder.join()
        } catch (error: CancellationException) {
            throw error
        } catch (error: SecurityException) {
            Log.e(TAG, "microphone denied", error)
            _state.update { it.copy(isListening = false, error = "Microphone permission needed") }
        } catch (error: Exception) {
            Log.e(TAG, "capture failed", error)
            _state.update { it.copy(isListening = false, error = error.message ?: "Dictation error") }
        } finally {
            _state.update { it.copy(capturing = false) }
            echoCanceler?.runCatching { release() }
            audioRecord?.runCatching {
                stop()
                release()
            }
            captureJob = null
        }
    }

    /** Read PCM frames, publish the mic level immediately, and hand samples to the decoder. */
    private fun produceFrames(
        audioRecord: AudioRecord,
        frames: SendChannel<FloatArray>,
    ) {
        val buffer = ShortArray(READ_CHUNK)
        while (capturing) {
            val read = audioRecord.read(buffer, 0, buffer.size)
            if (read <= 0) continue
            val samples = FloatArray(read) { buffer[it] / PCM16_FULL_SCALE }
            // Update the level straight off the read so the waveform stays smooth
            // regardless of how long decode takes.
            _state.update { it.copy(level = levelOf(samples)) }
            frames.trySend(samples)
        }
        frames.close()
    }

    /** Consume frames, run streaming inference, and publish raw partials then the final text. */
    private suspend fun decodeLoop(
        recognizer: OnlineRecognizer,
        frames: ReceiveChannel<FloatArray>,
    ) {
        val punct = punctuation
        val case = caser
        // Punctuation runs on its own worker fed by a conflated channel, so it always
        // works on the newest transcript (dropping stale intermediates) and never adds
        // latency to the decode path.
        val rawPartials = Channel<String>(Channel.CONFLATED)
        val punctJob = scope.launch { punctuateLoop(punct, case, rawPartials) }
        val stream = recognizer.createStream()
        var committed = ""
        try {
            for (samples in frames) {
                val startNs = System.nanoTime()
                stream.acceptWaveform(samples, SAMPLE_RATE)
                while (recognizer.isReady(stream)) recognizer.decode(stream)
                val decodeMs = (System.nanoTime() - startNs) / 1_000_000
                if (decodeMs > CHUNK_MS) Log.w(TAG, "decode slow: ${decodeMs}ms per ${CHUNK_MS}ms audio")
                val text = recognizer.getResult(stream).text
                val endpoint = recognizer.isEndpoint(stream)
                if (endpoint) {
                    committed = join(committed, text)
                    recognizer.reset(stream)
                }
                val partial = if (endpoint) committed else join(committed, text)
                // Hands-free: a pause after real speech ends the utterance, so stop
                // capturing and let the drain below emit the final text.
                if (endpoint && autoEndpoint && committed.isNotBlank()) capturing = false
                rawPartials.trySend(partial)
            }
            // Drain whatever is buffered so the last words are not lost. Stop the punctuation
            // worker before emitting the final so a late partial cannot overwrite it.
            stream.inputFinished()
            while (recognizer.isReady(stream)) recognizer.decode(stream)
            val rawFull = join(committed, recognizer.getResult(stream).text)
            rawPartials.close()
            punctJob.join()
            val full = punctuate(punct, case, rawFull).trim()
            if (discard) {
                _state.value = DictationState()
            } else {
                _state.update {
                    it.copy(
                        isListening = false,
                        partialText = full,
                        level = 0f,
                        finalText = full.ifBlank { null },
                    )
                }
            }
        } finally {
            stream.release()
        }
    }

    /** Punctuate the newest raw partial and publish it, skipping any stale intermediates. */
    private suspend fun punctuateLoop(
        punct: OfflinePunctuation?,
        case: OnlinePunctuation?,
        rawPartials: ReceiveChannel<String>,
    ) {
        for (raw in rawPartials) {
            _state.update { it.copy(partialText = punctuate(punct, case, raw)) }
        }
    }

    private fun openMicrophone(): AudioRecord {
        val minBuffer = AudioRecord.getMinBufferSize(SAMPLE_RATE, CHANNEL, ENCODING)
        val bufferSize = maxOf(minBuffer, READ_CHUNK * 2 * BUFFERS)
        return AudioRecord(
            MediaRecorder.AudioSource.VOICE_RECOGNITION,
            SAMPLE_RATE,
            CHANNEL,
            ENCODING,
            bufferSize,
        )
    }
}

private const val TAG = "SottoDictation"
private const val SAMPLE_RATE = 16_000
private const val CHANNEL = AudioFormat.CHANNEL_IN_MONO
private const val ENCODING = AudioFormat.ENCODING_PCM_16BIT
private const val STT_DIR = "stt-en"
private const val PUNCT_DIR = "punct-en"
private const val CASE_DIR = "case-en"

// 100 ms frames at 16 kHz: small enough for responsive partials and a smooth level.
private const val READ_CHUNK = 1_600
private const val CHUNK_MS = 100
private const val BUFFERS = 4
private const val PCM16_FULL_SCALE = 32_768f
private const val NOISE_FLOOR = 0.012f
private const val LEVEL_GAIN = 7f

/** The large LibriSpeech + GigaSpeech English streaming zipformer (int8), read from assets. */
private fun buildRecognizer(assets: AssetManager): OnlineRecognizer {
    val encoder = "$STT_DIR/encoder-epoch-99-avg-1.int8.onnx"
    val decoder = "$STT_DIR/decoder-epoch-99-avg-1.int8.onnx"
    val joiner = "$STT_DIR/joiner-epoch-99-avg-1.int8.onnx"
    val tokens = "$STT_DIR/tokens.txt"
    requireAssets(assets, encoder, decoder, joiner, tokens)
    val model =
        OnlineModelConfig(
            transducer = OnlineTransducerModelConfig(encoder = encoder, decoder = decoder, joiner = joiner),
            tokens = tokens,
            numThreads = 4,
            modelType = "zipformer",
        )
    val config =
        OnlineRecognizerConfig(
            featConfig = FeatureConfig(sampleRate = SAMPLE_RATE, featureDim = 80),
            modelConfig = model,
            endpointConfig = EndpointConfig(),
            enableEndpoint = true,
        )
    return OnlineRecognizer(assets, config)
}

/** The CT-Transformer punctuation model (int8, zh-en), read from assets. */
private fun buildPunctuation(assets: AssetManager): OfflinePunctuation {
    val model = "$PUNCT_DIR/model.int8.onnx"
    requireAssets(assets, model)
    val config = OfflinePunctuationConfig(model = OfflinePunctuationModelConfig(ctTransformer = model, numThreads = 1))
    return OfflinePunctuation(assets, config)
}

/** The CNN-BiLSTM truecasing model (int8), read from assets; used only to recover casing. */
private fun buildCaser(assets: AssetManager): OnlinePunctuation {
    val model = "$CASE_DIR/model.int8.onnx"
    val vocab = "$CASE_DIR/bpe.vocab"
    requireAssets(assets, model, vocab)
    val config =
        OnlinePunctuationConfig(
            model = OnlinePunctuationModelConfig(cnnBilstm = model, bpeVocab = vocab, numThreads = 1),
        )
    return OnlinePunctuation(assets, config)
}

/** Turn on the platform acoustic echo canceler for [sessionId], if the device has one. */
private fun enableEchoCancellation(sessionId: Int): AcousticEchoCanceler? {
    if (!AcousticEchoCanceler.isAvailable()) return null
    return runCatching {
        AcousticEchoCanceler.create(sessionId)?.apply { enabled = true }
    }.onFailure { Log.w(TAG, "echo canceler unavailable", it) }.getOrNull()
}

/** Prepend the already-finalized text to the current hypothesis, both trimmed of blanks. */
private fun join(
    prefix: String,
    next: String,
): String = listOf(prefix, next).filter { it.isNotBlank() }.joinToString(" ")

/**
 * RMS amplitude of a frame mapped to a 0..1 waveform level. Ambient noise below
 * [NOISE_FLOOR] collapses to 0 so silence reads as flat, and the rest is scaled by
 * [LEVEL_GAIN] then run through a square-root curve so ordinary speech fills most of the
 * bar (quiet and mid levels are expanded) while peaks still stand out.
 */
private fun levelOf(samples: FloatArray): Float {
    if (samples.isEmpty()) return 0f
    var sum = 0.0
    for (sample in samples) sum += (sample * sample).toDouble()
    val rms = sqrt(sum / samples.size).toFloat()
    val gated = ((rms - NOISE_FLOOR) * LEVEL_GAIN).coerceIn(0f, 1f)
    return sqrt(gated)
}
