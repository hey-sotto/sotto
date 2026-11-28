// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.voice

import android.content.Context
import android.media.AudioAttributes
import android.media.AudioFocusRequest
import android.media.AudioFormat
import android.media.AudioManager
import android.media.AudioTrack
import android.util.Log
import com.doyledit.sotto.assist.AssistantRoleController
import com.k2fsa.sherpa.onnx.OfflineTts
import com.k2fsa.sherpa.onnx.OfflineTtsConfig
import com.k2fsa.sherpa.onnx.OfflineTtsKokoroModelConfig
import com.k2fsa.sherpa.onnx.OfflineTtsModelConfig
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.channels.Channel
import kotlinx.coroutines.channels.ReceiveChannel
import kotlinx.coroutines.coroutineScope
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch
import kotlinx.coroutines.withTimeoutOrNull
import java.io.File
import java.util.concurrent.atomic.AtomicReference
import kotlin.coroutines.coroutineContext

/**
 * On-device text-to-speech via sherpa-onnx Kokoro, so spoken replies stay fully local
 * (nothing leaves the phone) and work off-network. Speech streams sentence by sentence:
 * each sentence is synthesized and written to a streaming [AudioTrack] whose buffer holds
 * a few seconds, so the next sentence generates while the current one plays.
 *
 * There are two ways in. [speak] voices a whole, finished string (used for the settings
 * voice preview). The streaming trio [startStreaming], [submit], [endStreaming] voices a
 * reply as it is still being generated: the voice loop hands over each sentence the moment
 * the model completes it (via [StreamingSpeechSegmenter]), so the first words are audible
 * while later words are still being written. [stop] cuts off either (a barge-in or leaving
 * voice mode).
 *
 * Kokoro phonemizes through espeak-ng, whose data must live on the real filesystem, so
 * the bundled `espeak-ng-data` is unpacked from assets to the app's files dir once. The
 * ~330 MB model is read straight from assets. [close] releases everything.
 *
 * Arguments:
 *     appContext: The application context; assets, audio, and the files dir come from it.
 *     holdsAssistantRole: Whether Sotto is the phone's assistant, which decides how spoken
 *         replies are routed (issue #289). Read once, on the first reply, off the main thread.
 */
class OnDeviceTts(
    private val appContext: Context,
    private val holdsAssistantRole: () -> Boolean = { AssistantRoleController.forContext(appContext).holdsRole },
) : SpeechEngine {
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Default)

    @Volatile private var tts: OfflineTts? = null
    private var speakJob: Job? = null

    // The open streaming session's chunk queue, if a reply is being spoken as it generates.
    private var streamQueue: Channel<String>? = null

    private val _isLoaded = MutableStateFlow(false)

    /** True once the Kokoro voice has loaded; a reply that arrives earlier waits for it ([awaitVoiceLoaded]). */
    val isLoaded: StateFlow<Boolean> = _isLoaded.asStateFlow()

    private val _isSpeaking = MutableStateFlow(false)
    val isSpeaking: StateFlow<Boolean> = _isSpeaking.asStateFlow()

    // Spoken-reply audio, routed as assistant speech only while Sotto actually holds the
    // assistant role and as media otherwise, since the system mutes assistant-usage audio for an
    // app that is not the registered assistant (see [speechAudioUsage]). Resolved lazily, on the
    // first spoken reply rather than at construction: reading the role is a binder call, and the
    // engine is built on the tap that enters voice mode, on the main thread.
    private val speechAttributes by lazy {
        AudioAttributes.Builder()
            .setUsage(speechAudioUsage(holdsAssistantRole()))
            .setContentType(AudioAttributes.CONTENT_TYPE_SPEECH)
            .build()
    }
    private val audioManager = appContext.getSystemService(Context.AUDIO_SERVICE) as AudioManager
    private val focusRequest by lazy {
        AudioFocusRequest
            .Builder(AudioManager.AUDIOFOCUS_GAIN_TRANSIENT_MAY_DUCK)
            .setAudioAttributes(speechAttributes)
            .build()
    }

    init {
        // Build the voice once, eagerly, off the main thread: unpacking espeak data and
        // loading the ~330 MB model must not block the first reply.
        Log.i(TAG, "loading voice…")
        scope.launch {
            tts =
                runCatching { buildTts(appContext) }
                    .onFailure { Log.e(TAG, "voice load failed", it) }
                    .getOrNull()
            _isLoaded.value = tts != null
            Log.i(TAG, "voice ready=${tts != null}")
        }
    }

    /** Speak [text] aloud with the given voice and pace, cancelling any reply in progress. */
    fun speak(
        text: String,
        speakerId: Int = DEFAULT_SPEAKER,
        speed: Float = DEFAULT_SPEED,
    ) {
        val engine = tts ?: return
        if (text.isBlank()) return
        Log.i(TAG, "speak ${text.length} chars, speaker=$speakerId speed=$speed")
        cancelSpeech()
        // Set synchronously so an observer sees speaking before the coroutine starts.
        _isSpeaking.value = true
        val sentences = Channel<String>(Channel.UNLIMITED)
        for (chunk in SpeechChunking.splitChunks(SpeechChunking.normalize(text))) sentences.trySend(chunk)
        sentences.close()
        speakJob = launchPlayback(engine, sentences, speakerId, speed)
    }

    /**
     * Speak [text] after whatever reply is already playing, and suspend until it has been heard.
     * Used for a spoken tool confirmation (docs/specs/tools.md section 3.4), which arrives in the
     * middle of a turn: an open streaming reply is ended, so the sentences it already queued
     * ("Okay, texting Mom.") finish first (bounded by [DRAIN_LIMIT_MS]), then the question plays.
     * The voice loop opens a fresh stream for any reply text that follows.
     *
     * Throws when the voice is not loaded, synthesis fails, or the speech is cut off by another
     * [speak] or [stop], since the caller must not listen for an answer to a question nobody
     * heard. Cancelling the call stops the speech.
     *
     * Arguments:
     *     text: The words to speak.
     *     speakerId: The voice to speak them in.
     *     speed: The pace.
     */
    override suspend fun speakAndAwait(
        text: String,
        speakerId: Int,
        speed: Float,
    ) {
        if (text.isBlank()) return
        endStreaming()
        withTimeoutOrNull(DRAIN_LIMIT_MS) { isSpeaking.first { !it } }
        val engine = checkNotNull(tts) { "The voice is not loaded yet." }
        cancelSpeech()
        _isSpeaking.value = true
        val sentences = Channel<String>(Channel.UNLIMITED)
        for (chunk in SpeechChunking.splitChunks(SpeechChunking.normalize(text))) sentences.trySend(chunk)
        sentences.close()
        val failure = AtomicReference<Exception?>(null)
        val job = launchPlayback(engine, sentences, speakerId, speed) { failure.set(it) }
        speakJob = job
        try {
            job.join()
        } catch (cancelled: CancellationException) {
            if (speakJob === job) stop()
            throw cancelled
        }
        failure.get()?.let { throw it }
        check(!job.isCancelled) { "The question was cut off." }
    }

    /**
     * Open a streaming reply: speak [submit]ted chunks as they arrive, so the first sentence
     * plays while the model is still writing the rest. Cancels any reply in progress.
     */
    fun startStreaming(
        speakerId: Int = DEFAULT_SPEAKER,
        speed: Float = DEFAULT_SPEED,
    ) {
        val engine = tts ?: return
        Log.i(TAG, "startStreaming speaker=$speakerId speed=$speed")
        cancelSpeech()
        // Set synchronously so an observer sees speaking before the first chunk arrives.
        _isSpeaking.value = true
        val sentences = Channel<String>(Channel.UNLIMITED)
        streamQueue = sentences
        speakJob = launchPlayback(engine, sentences, speakerId, speed)
    }

    /** Queue one ready-to-speak chunk onto the current streaming session. */
    fun submit(chunk: String) {
        if (chunk.isBlank()) return
        streamQueue?.trySend(chunk)
    }

    /** No more chunks are coming: let the session finish playing what is queued. */
    fun endStreaming() {
        streamQueue?.close()
        streamQueue = null
    }

    /** Cut off current speech (a barge-in or leaving voice mode). */
    fun stop() {
        cancelSpeech()
        _isSpeaking.value = false
    }

    /** Tear down any active speech: close a streaming queue and cancel the playback job. */
    private fun cancelSpeech() {
        streamQueue?.close()
        streamQueue = null
        speakJob?.cancel()
        speakJob = null
    }

    /** Run the synthesize/play pipeline over [sentences] on the background scope. */
    @Suppress("TooGenericExceptionCaught")
    private fun launchPlayback(
        engine: OfflineTts,
        sentences: ReceiveChannel<String>,
        speakerId: Int,
        speed: Float,
        onFailure: (Exception) -> Unit = {},
    ): Job {
        val startNs = System.nanoTime()
        return scope.launch {
            try {
                playSentences(engine, sentences, speakerId, speed, startNs)
            } catch (error: CancellationException) {
                throw error
            } catch (error: Exception) {
                Log.e(TAG, "synthesis failed", error)
                onFailure(error)
            } finally {
                _isSpeaking.value = false
            }
        }
    }

    /** Release the voice and cancel the background scope; call when disposed for good. */
    fun close() {
        stop()
        // Release only after synthesis has stopped: freeing the model mid generate() crashes.
        scope.coroutineContext[Job]?.invokeOnCompletion {
            tts?.release()
            tts = null
        }
        scope.cancel()
    }

    private suspend fun playSentences(
        engine: OfflineTts,
        sentences: ReceiveChannel<String>,
        speakerId: Int,
        speed: Float,
        startNs: Long,
    ) = coroutineScope {
        // Pipeline: a producer synthesizes each ready chunk into a queue while this coroutine
        // plays them as they arrive, so the first words are heard after one sentence instead
        // of after the whole reply. Chunks are already normalized and split (SpeechChunking).
        // Each plays from its own static buffer (a streaming track underruns and drops audio
        // on this device). Audio focus ducks other playback for the whole utterance.
        val queue = Channel<ShortArray>(Channel.UNLIMITED)
        launch {
            var index = 0
            for (sentence in sentences) {
                if (!isActive) break
                val genStart = System.nanoTime()
                val pcm = toPcm16(engine.generate(sentence, speakerId, speed).samples)
                Log.i(TAG, "gen[$index] ${elapsedMs(genStart)}ms ${pcm.size}smp t=${elapsedMs(startNs)}ms")
                if (pcm.isNotEmpty()) queue.trySend(pcm)
                index++
            }
            queue.close()
        }
        audioManager.requestAudioFocus(focusRequest)
        try {
            var index = 0
            for (pcm in queue) {
                if (!isActive) break
                Log.i(TAG, "play[$index] start (t=${elapsedMs(startNs)}ms, ${pcm.size}smp)")
                playClip(speechAttributes, engine.sampleRate(), pcm)
                index++
            }
            Log.i(TAG, "done (t=${elapsedMs(startNs)}ms)")
        } finally {
            audioManager.abandonAudioFocusRequest(focusRequest)
        }
    }

    private companion object {
        const val DEFAULT_SPEAKER = 0
        const val DEFAULT_SPEED = 1.0f

        // How long a confirmation waits for the reply already playing before it speaks anyway.
        const val DRAIN_LIMIT_MS = 15_000L
    }
}

private const val TAG = "SottoTts"
private const val TTS_DIR = "tts-en"
private const val ESPEAK_DIR = "espeak-ng-data"
private const val MARKER = ".unpacked"
private const val ESPEAK_VERSION = "kokoro-en-v0_19"
private const val BYTES_PER_SAMPLE = 2
private const val DRAIN_POLL_MS = 20L
private const val MAX_DRAIN_STALLS = 50

// 16-bit PCM, not float: float output does not route to some sinks (e.g. Bluetooth)
// and plays back silently there.
private const val ENCODING = AudioFormat.ENCODING_PCM_16BIT

/** Play one clip on its own static track and wait for it to finish so the tail is intact. */
private suspend fun playClip(
    attributes: AudioAttributes,
    sampleRate: Int,
    pcm: ShortArray,
) {
    val track = buildTrack(attributes, sampleRate, pcm.size)
    try {
        track.write(pcm, 0, pcm.size, AudioTrack.WRITE_BLOCKING)
        track.play()
        drain(track, pcm.size)
    } finally {
        runCatching {
            track.stop()
            track.release()
        }
    }
}

/** Wait for the buffered audio to finish playing so the tail is not cut off. */
private suspend fun drain(
    track: AudioTrack,
    totalFrames: Int,
) {
    var stalls = 0
    while (coroutineContext.isActive && track.playbackHeadPosition < totalFrames && stalls < MAX_DRAIN_STALLS) {
        val before = track.playbackHeadPosition
        delay(DRAIN_POLL_MS)
        if (track.playbackHeadPosition == before) stalls++ else stalls = 0
    }
}

/** A static track sized to hold the whole clip: no streaming, so nothing underruns. */
private fun buildTrack(
    attributes: AudioAttributes,
    sampleRate: Int,
    frames: Int,
): AudioTrack =
    AudioTrack.Builder()
        .setAudioAttributes(attributes)
        .setAudioFormat(
            AudioFormat.Builder()
                .setSampleRate(sampleRate)
                .setChannelMask(AudioFormat.CHANNEL_OUT_MONO)
                .setEncoding(ENCODING)
                .build(),
        ).setBufferSizeInBytes(frames * BYTES_PER_SAMPLE)
        .setTransferMode(AudioTrack.MODE_STATIC)
        .build()

private fun buildTts(appContext: Context): OfflineTts {
    val espeakDir = File(appContext.filesDir, ESPEAK_DIR)
    unpackEspeak(appContext, espeakDir)
    val config =
        OfflineTtsConfig(
            model =
                OfflineTtsModelConfig(
                    kokoro =
                        OfflineTtsKokoroModelConfig(
                            model = "$TTS_DIR/model.onnx",
                            voices = "$TTS_DIR/voices.bin",
                            tokens = "$TTS_DIR/tokens.txt",
                            dataDir = espeakDir.absolutePath,
                            lang = "en",
                        ),
                    numThreads = 4,
                ),
        )
    return OfflineTts(appContext.assets, config)
}

/** Copy the bundled espeak data to the files dir once (espeak reads it by path). */
private fun unpackEspeak(
    appContext: Context,
    dest: File,
) {
    if (File(dest, MARKER).exists()) return
    dest.deleteRecursively()
    copyAssetTree(appContext, "$TTS_DIR/$ESPEAK_DIR", dest)
    File(dest, MARKER).writeText(ESPEAK_VERSION)
    Log.i(TAG, "espeak data unpacked to ${dest.absolutePath}")
}

private fun copyAssetTree(
    appContext: Context,
    assetPath: String,
    dest: File,
) {
    val children = appContext.assets.list(assetPath).orEmpty()
    if (children.isEmpty()) {
        dest.parentFile?.mkdirs()
        appContext.assets.open(assetPath).use { input ->
            dest.outputStream().use { input.copyTo(it) }
        }
    } else {
        dest.mkdirs()
        for (child in children) copyAssetTree(appContext, "$assetPath/$child", File(dest, child))
    }
}

/** Milliseconds elapsed since a [System.nanoTime] reading, for pipeline timing logs. */
private fun elapsedMs(startNs: Long): Long = (System.nanoTime() - startNs) / 1_000_000

/** Convert Kokoro's [-1, 1] float samples to signed 16-bit PCM for the most portable route. */
private fun toPcm16(samples: FloatArray): ShortArray {
    return ShortArray(samples.size) {
        (samples[it].coerceIn(-1f, 1f) * Short.MAX_VALUE).toInt().toShort()
    }
}
