// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.voice

import android.content.Context
import android.content.res.AssetManager
import android.media.AudioFormat
import android.media.AudioRecord
import android.media.MediaRecorder
import android.media.audiofx.AcousticEchoCanceler
import android.util.Log
import com.doyledit.sotto.voice.bias.SpeechBias
import com.doyledit.sotto.voice.bias.SpeechBiasSource
import com.doyledit.sotto.voice.bias.forCapture
import com.doyledit.sotto.voice.macstt.MacDictationFlow
import com.doyledit.sotto.voice.macstt.MacSttReport
import com.doyledit.sotto.voice.macstt.MacTranscriber
import com.k2fsa.sherpa.onnx.OfflinePunctuation
import com.k2fsa.sherpa.onnx.OfflinePunctuationConfig
import com.k2fsa.sherpa.onnx.OfflinePunctuationModelConfig
import com.k2fsa.sherpa.onnx.OnlinePunctuation
import com.k2fsa.sherpa.onnx.OnlinePunctuationConfig
import com.k2fsa.sherpa.onnx.OnlinePunctuationModelConfig
import com.k2fsa.sherpa.onnx.OnlineRecognizer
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
import kotlinx.coroutines.withContext
import kotlin.math.sqrt

/**
 * Live dictation state: the growing partial text, mic level for the waveform, outcome.
 *
 * [rawFull] is the final transcript after `SpeechBias.correct` and before punctuation and
 * truecasing, published beside [finalText]. Only the phone's fast-path matcher reads it (the
 * zipformer writes numbers as words, which the grammar expects); everything else reads [finalText].
 * When the Mac's transcript was used both fields carry it (see `macstt/MacTextMerge`).
 */
data class DictationState(
    val isListening: Boolean = false,
    val capturing: Boolean = false,
    val partialText: String = "",
    val level: Float = 0f,
    val finalText: String? = null,
    val rawFull: String? = null,
    /** How the Mac's transcript fared for the capture that produced [finalText]; content-free. */
    val macReport: MacSttReport? = null,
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
 *
 * Each capture is biased toward commands and contact names (issue #450): [bias] supplies the
 * hotword phrases its stream is created with (rebuilt per capture, so a contact change needs no
 * model reload) and the slot-only name correction applied to the final text before it is
 * punctuated. Partials are shown uncorrected. See [SttDecoding] for the decoder settings.
 *
 * Arguments:
 *     appContext: The application context.
 *     bias: Where each capture's hotwords and name correction come from.
 *     macTranscriber: Opens each capture's upload to the Mac. A yes or no capture ([contactBias]
 *         false) never uses it. See the voice guide.
 */
@Suppress("TooManyFunctions") // one cohesive engine: capture + decode + punctuate + lifecycle
class OnDeviceDictation(
    private val appContext: Context,
    private val bias: SpeechBiasSource = SpeechBiasSource.NONE,
    private val macTranscriber: MacTranscriber = MacTranscriber.None,
) : DictationEngine {
    private val _state = MutableStateFlow(DictationState())
    override val state: StateFlow<DictationState> = _state.asStateFlow()

    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Default)

    @Volatile private var recognizer: OnlineRecognizer? = null

    /** How [recognizer] decodes; read before handing a stream any hotwords. */
    @Volatile private var decoding: SttDecoding = SttDecoding.GREEDY

    @Volatile private var punctuation: OfflinePunctuation? = null

    @Volatile private var caser: OnlinePunctuation? = null

    @Volatile private var capturing = false

    private val coordinator =
        CaptureCoordinator(
            _state,
            setCapturing = { capturing = it },
            launch = { capture -> captureJob = scope.launch { captureLoop(capture) } },
        )
    private val ledger = coordinator.ledger

    /** Hands-free mode: finalize automatically when the speaker pauses (an endpoint), so
     * voice mode can segment utterances without a manual confirm. */
    @Volatile private var autoEndpoint = false

    /** Whether the capture being started is biased toward contact names (false for a yes or no). */
    @Volatile private var contactBias = true

    @Volatile private var captureJob: Job? = null

    /** The running capture's Mac path, so [cancel] can drop its upload at once. */
    @Volatile private var macFlow: MacDictationFlow? = null

    private val speechEndHooks = HookStack<() -> Unit>()

    /**
     * Run [hook] once when a capture ends because the speaker stopped (a hands-free pause, or the
     * hold released), before the final transcript lands. The turn timer's speech-end stamp
     * (issue #464). It carries nothing, runs on the capture thread (or on the caller of [stop])
     * and must be cheap; a throw is swallowed so timing can never break dictation. This engine is
     * shared by the in-app screen and the overlay: the newest installed hook runs, and removing
     * one never disturbs another.
     *
     * Arguments:
     *     hook: What to run at the end of speech.
     *
     * Returns:
     *     The removal to run when the installer goes away.
     */
    fun installSpeechEndHook(hook: () -> Unit): () -> Unit = speechEndHooks.install(hook)

    init {
        // Build the models once, eagerly, off the main thread so the first press is
        // instant rather than blocking on loading the large encoder into ONNX Runtime.
        // Punctuation is best-effort: if it fails, dictation still works (raw text).
        Log.i(TAG, "loading engines…")
        scope.launch {
            recognizer =
                runCatching { buildRecognizer(appContext.assets).also { decoding = it.second }.first }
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
            if (recognizer != null) coordinator.modelsReady()
        }
    }

    /**
     * Begin listening. If the model is still loading, capture starts when it lands. In
     * [handsFree] mode the utterance finalizes on its own when the speaker pauses;
     * otherwise it finalizes on [stop] (the composer's confirm).
     */
    override fun start(
        handsFree: Boolean,
        contactBias: Boolean,
    ) {
        autoEndpoint = handsFree
        this.contactBias = contactBias
        Log.i(TAG, "start(handsFree=$handsFree) recognizerReady=${recognizer != null}")
        coordinator.start(ready = recognizer != null)
    }

    /** Stop capturing; the recognizer is drained and emits its final result. */
    override fun stop() {
        if (capturing) speechEnded()
        coordinator.stop()
    }

    /** Abandon the session and drop any pending transcript (a dismissal or after commit).
     * Clears state at once so a stale transcript cannot leak to the next consumer of the
     * shared engine; the capture loop's discard path also settles on a clean state. */
    override fun cancel() {
        macFlow?.cancel()
        coordinator.cancel()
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

    private fun speechEnded() {
        runCatching { speechEndHooks.top()?.invoke() }
    }

    @Suppress("TooGenericExceptionCaught")
    private suspend fun captureLoop(capture: CaptureLedger.Capture) {
        val recognizer = recognizer ?: return
        // Opened at capture start so the upload is ready for the first frame; a capture that ends any
        // way at all closes it in the finally below.
        val mac = MacDictationFlow(macTranscriber, contactBias)
        macFlow = mac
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
            if (ledger.mayPublish(capture)) _state.update { it.copy(capturing = true) }
            // Read + level metering runs here; the heavy ASR decode runs on its own
            // coroutine fed by this channel, so slow inference never stutters the mic
            // capture or the waveform. A short pause on stop lets the decoder drain.
            val frames = Channel<FloatArray>(Channel.UNLIMITED)
            val decoder = scope.launch { decodeLoop(recognizer, frames, capture, mac) }
            produceFrames(audioRecord, frames, capture, mac)
            decoder.join()
        } catch (error: CancellationException) {
            throw error
        } catch (error: SecurityException) {
            Log.e(TAG, "microphone denied", error)
            ledger.publishIfLive(capture) {
                _state.update { it.copy(isListening = false, error = "Microphone permission needed") }
            }
        } catch (error: Exception) {
            Log.e(TAG, "capture failed", error)
            ledger.publishIfLive(capture) {
                _state.update { it.copy(isListening = false, error = error.message ?: "Dictation error") }
            }
        } finally {
            // A discarded capture's state was cleared by cancel, and a fresh capture may own it now.
            if (ledger.mayPublish(capture)) _state.update { it.copy(capturing = false) }
            echoCanceler?.runCatching { release() }
            audioRecord?.runCatching {
                stop()
                release()
            }
            mac.cancel()
            if (macFlow === mac) macFlow = null
            captureJob = null
            // A start made while this capture was unwinding begins now that the recorder is free.
            coordinator.ended(capture)
        }
    }

    /** Read PCM frames, publish the mic level immediately, and hand samples to the decoder. */
    private fun produceFrames(
        audioRecord: AudioRecord,
        frames: SendChannel<FloatArray>,
        capture: CaptureLedger.Capture,
        mac: MacDictationFlow,
    ) {
        val buffer = ShortArray(READ_CHUNK)
        while (capturing) {
            val read = audioRecord.read(buffer, 0, buffer.size)
            if (read <= 0) continue
            val samples = FloatArray(read) { buffer[it] / PCM16_FULL_SCALE }
            // Update the level straight off the read so the waveform stays smooth
            // regardless of how long decode takes.
            if (ledger.mayPublish(capture)) _state.update { it.copy(level = levelOf(samples)) }
            frames.trySend(samples)
            mac.offer(samples)
        }
        frames.close()
        // The speaker stopped (endpoint, release, or a cancel, which the flow ignores): the body ends
        // now and the Mac's answer is awaited beside the decoder's drain.
        mac.endOfSpeech()
    }

    /** Consume frames, run streaming inference, and publish raw partials then the final text. */
    private suspend fun decodeLoop(
        recognizer: OnlineRecognizer,
        frames: ReceiveChannel<FloatArray>,
        capture: CaptureLedger.Capture,
        mac: MacDictationFlow,
    ) {
        val punct = punctuation
        val case = caser
        // Punctuation runs on its own worker fed by a conflated channel, so it always
        // works on the newest transcript (dropping stale intermediates) and never adds
        // latency to the decode path.
        val rawPartials = Channel<String>(Channel.CONFLATED)
        val punctJob = scope.launch { punctuateLoop(punct, case, rawPartials, capture) }
        // Built per capture, before any audio is decoded (frames queue in the channel meanwhile),
        // so the stream's hotwords follow the contact book as it is now.
        val bias = currentBias()
        val stream = recognizer.createStream(decoding.streamHotwords(bias.hotwords))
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
                if (endpoint && autoEndpoint && committed.isNotBlank()) {
                    speechEnded()
                    capturing = false
                }
                rawPartials.trySend(partial)
            }
            // Drain whatever is buffered so the last words are not lost. Stop the punctuation
            // worker before emitting the final so a late partial cannot overwrite it.
            stream.inputFinished()
            while (recognizer.isReady(stream)) recognizer.decode(stream)
            val heard = join(committed, recognizer.getResult(stream).text)
            // The correction is the last step before the transcript is used, so a failure in it
            // must cost the owner the correction only, never the transcript.
            val rawFull =
                runCatching { bias.correct(heard) }
                    .onFailure { Log.w(TAG, "name correction failed", it) }
                    .getOrDefault(heard)
            rawPartials.close()
            punctJob.join()
            // The Mac's text, when it arrived in time, replaces the phone's raw and final text; the
            // phone's punctuation and truecasing run only when the phone's text is the one used.
            val phoneRaw = rawFull.trim().ifBlank { null }
            if (!ledger.mayPublish(capture)) mac.cancel()
            val phoneFinal = { punctuate(punct, case, rawFull).trim().ifBlank { null } }
            val resolution = mac.resolve(phoneRaw, phoneFinal, bias::correct, bias::nameSlot)
            val full = resolution.finalText.orEmpty()
            // A discarded capture publishes nothing, however a later start has reset the state.
            if (ledger.mayPublish(capture)) {
                _state.update {
                    it.copy(
                        isListening = false,
                        partialText = full,
                        level = 0f,
                        finalText = resolution.finalText,
                        rawFull = resolution.rawFull,
                        macReport = resolution.report,
                    )
                }
            }
        } finally {
            stream.release()
        }
    }

    /** This capture's bias, read off the main thread; any failure means no bias, never no dictation. */
    private suspend fun currentBias(): SpeechBias {
        val biased = contactBias
        return withContext(Dispatchers.IO) { bias.forCapture(biased) }
    }

    /** Punctuate the newest raw partial and publish it, skipping any stale intermediates. */
    private suspend fun punctuateLoop(
        punct: OfflinePunctuation?,
        case: OnlinePunctuation?,
        rawPartials: ReceiveChannel<String>,
        capture: CaptureLedger.Capture,
    ) {
        for (raw in rawPartials) {
            val text = punctuate(punct, case, raw)
            if (ledger.mayPublish(capture)) _state.update { it.copy(partialText = text) }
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
internal const val READ_CHUNK = 1_600
private const val CHUNK_MS = 100
private const val BUFFERS = 4
private const val PCM16_FULL_SCALE = 32_768f
private const val NOISE_FLOOR = 0.012f
private const val LEVEL_GAIN = 7f

/**
 * The large LibriSpeech + GigaSpeech English streaming zipformer (int8), read from assets, and how
 * it decodes: modified beam search with hotwords when the model's `bpe.vocab` is bundled, greedy
 * search otherwise (see [SttDecoding]).
 */
private fun buildRecognizer(assets: AssetManager): Pair<OnlineRecognizer, SttDecoding> {
    val config = sttRecognizerConfig(STT_DIR, SAMPLE_RATE, SttDecoding.GREEDY)
    val transducer = config.modelConfig.transducer
    requireAssets(assets, transducer.encoder, transducer.decoder, transducer.joiner, config.modelConfig.tokens)
    val vocab = "$STT_DIR/bpe.vocab"
    val hasVocab = runCatching { assets.open(vocab).close() }.isSuccess
    if (!hasVocab) Log.w(TAG, "no $vocab: greedy decoding, no command or contact hotwords")
    val decoding = SttDecoding.forVocab(vocab.takeIf { hasVocab })
    return OnlineRecognizer(assets, sttRecognizerConfig(STT_DIR, SAMPLE_RATE, decoding)) to decoding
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
