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
import kotlinx.coroutines.coroutineScope
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch
import java.io.File
import kotlin.coroutines.coroutineContext

/**
 * On-device text-to-speech via sherpa-onnx Kokoro, so spoken replies stay fully local
 * (nothing leaves the phone) and work off-network. Speech streams sentence by sentence:
 * each sentence is synthesized and written to a streaming [AudioTrack] whose buffer holds
 * a few seconds, so the next sentence generates while the current one plays.
 *
 * Kokoro phonemizes through espeak-ng, whose data must live on the real filesystem, so
 * the bundled `espeak-ng-data` is unpacked from assets to the app's files dir once. The
 * ~330 MB model is read straight from assets. Call [speak] to voice a reply and [stop] to
 * cut it off (a barge-in or leaving voice mode); [close] releases everything.
 */
class OnDeviceTts(
    private val appContext: Context,
) {
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Default)

    @Volatile private var tts: OfflineTts? = null
    private var speakJob: Job? = null

    private val _isSpeaking = MutableStateFlow(false)
    val isSpeaking: StateFlow<Boolean> = _isSpeaking.asStateFlow()

    // Spoken-reply audio. USAGE_MEDIA (not USAGE_ASSISTANT): the system mutes assistant-
    // usage audio unless the app is the registered active assistant, so replies were
    // silently muted at the mixer. Media routes to the active output and is always audible.
    private val speechAttributes =
        AudioAttributes.Builder()
            .setUsage(AudioAttributes.USAGE_MEDIA)
            .setContentType(AudioAttributes.CONTENT_TYPE_SPEECH)
            .build()
    private val audioManager = appContext.getSystemService(Context.AUDIO_SERVICE) as AudioManager
    private val focusRequest =
        AudioFocusRequest
            .Builder(AudioManager.AUDIOFOCUS_GAIN_TRANSIENT_MAY_DUCK)
            .setAudioAttributes(speechAttributes)
            .build()

    init {
        // Build the voice once, eagerly, off the main thread: unpacking espeak data and
        // loading the ~330 MB model must not block the first reply.
        Log.i(TAG, "loading voice…")
        scope.launch {
            tts =
                runCatching { buildTts() }
                    .onFailure { Log.e(TAG, "voice load failed", it) }
                    .getOrNull()
            Log.i(TAG, "voice ready=${tts != null}")
        }
    }

    /** Speak [text] aloud with the given voice and pace, cancelling any reply in progress. */
    @Suppress("TooGenericExceptionCaught")
    fun speak(
        text: String,
        speakerId: Int = DEFAULT_SPEAKER,
        speed: Float = DEFAULT_SPEED,
    ) {
        val engine = tts ?: return
        if (text.isBlank()) return
        val startNs = System.nanoTime()
        Log.i(TAG, "speak ${text.length} chars, speaker=$speakerId speed=$speed")
        speakJob?.cancel()
        // Set synchronously so an observer sees speaking before the coroutine starts.
        _isSpeaking.value = true
        speakJob =
            scope.launch {
                try {
                    synthesize(engine, text, speakerId, speed, startNs)
                } catch (error: CancellationException) {
                    throw error
                } catch (error: Exception) {
                    Log.e(TAG, "synthesis failed", error)
                } finally {
                    _isSpeaking.value = false
                }
            }
    }

    /** Cut off current speech (a barge-in or leaving voice mode). */
    fun stop() {
        speakJob?.cancel()
        speakJob = null
        _isSpeaking.value = false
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

    private suspend fun synthesize(
        engine: OfflineTts,
        text: String,
        speakerId: Int,
        speed: Float,
        startNs: Long,
    ) = coroutineScope {
        // Pipeline: a producer generates sentences ahead into a queue while this coroutine
        // plays each as it arrives, so the first words are heard after one sentence instead
        // of after the whole reply. Each sentence plays from its own static buffer (a
        // streaming track underruns and drops audio on this device). Audio focus ducks
        // other playback for the whole utterance.
        val queue = Channel<ShortArray>(Channel.UNLIMITED)
        launch {
            var index = 0
            for (sentence in splitChunks(pronounce(stripMarkdown(text)))) {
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
                playClip(engine.sampleRate(), pcm)
                index++
            }
            Log.i(TAG, "done (t=${elapsedMs(startNs)}ms)")
        } finally {
            audioManager.abandonAudioFocusRequest(focusRequest)
        }
    }

    private suspend fun playClip(
        sampleRate: Int,
        pcm: ShortArray,
    ) {
        val track = buildTrack(sampleRate, pcm.size)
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
        sampleRate: Int,
        frames: Int,
    ): AudioTrack =
        AudioTrack.Builder()
            .setAudioAttributes(speechAttributes)
            .setAudioFormat(
                AudioFormat.Builder()
                    .setSampleRate(sampleRate)
                    .setChannelMask(AudioFormat.CHANNEL_OUT_MONO)
                    .setEncoding(ENCODING)
                    .build(),
            ).setBufferSizeInBytes(frames * BYTES_PER_SAMPLE)
            .setTransferMode(AudioTrack.MODE_STATIC)
            .build()

    private fun buildTts(): OfflineTts {
        val espeakDir = File(appContext.filesDir, ESPEAK_DIR)
        unpackEspeak(espeakDir)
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
    private fun unpackEspeak(dest: File) {
        if (File(dest, MARKER).exists()) return
        dest.deleteRecursively()
        copyAssetTree("$TTS_DIR/$ESPEAK_DIR", dest)
        File(dest, MARKER).writeText(ESPEAK_VERSION)
        Log.i(TAG, "espeak data unpacked to ${dest.absolutePath}")
    }

    private fun copyAssetTree(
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
            for (child in children) copyAssetTree("$assetPath/$child", File(dest, child))
        }
    }

    private companion object {
        const val TAG = "SottoTts"
        const val TTS_DIR = "tts-en"
        const val ESPEAK_DIR = "espeak-ng-data"
        const val MARKER = ".unpacked"
        const val ESPEAK_VERSION = "kokoro-en-v0_19"
        const val DEFAULT_SPEAKER = 0
        const val DEFAULT_SPEED = 1.0f
        const val BYTES_PER_SAMPLE = 2
        const val DRAIN_POLL_MS = 20L
        const val MAX_DRAIN_STALLS = 50

        // 16-bit PCM, not float: float output does not route to some sinks (e.g. Bluetooth)
        // and plays back silently there.
        const val ENCODING = AudioFormat.ENCODING_PCM_16BIT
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

/**
 * Make the brand name speak the way it is meant to sound. espeak spells "SOTTO" out and
 * mispronounces it, so respell it phonetically ("SOH-toh") before synthesis.
 */
private fun pronounce(text: String): String = text.replace(Regex("\\bsotto\\b", RegexOption.IGNORE_CASE), BRAND_SPOKEN)

private const val BRAND_SPOKEN = "sohtoe"

/**
 * Strip markdown and emoji so they are not spoken aloud (the model formats replies and
 * adds emoji, and TTS would read "asterisk asterisk" or "smiling face with smiling eyes").
 * Turn links into their text, drop the syntax markers, and remove emoji and pictographs.
 */
private fun stripMarkdown(text: String): String =
    text
        .replace(Regex("\\[([^\\]]+)]\\([^)]*\\)"), "$1")
        .replace(Regex("[*_`#>]"), " ")
        // Emoji and pictographs: supplementary-plane characters (surrogate pairs) plus the
        // BMP symbol/dingbat/arrow ranges, variation selectors, and the zero-width joiner.
        .replace(Regex("[\\uD800-\\uDBFF][\\uDC00-\\uDFFF]"), "")
        .replace(Regex("[\\u2190-\\u27BF\\u2B00-\\u2BFF\\uFE00-\\uFE0F\\u200D\\u2122\\u2139]"), "")
        .replace(Regex("\\s+"), " ")
        .trim()

/**
 * Split a reply into short chunks so the first words are heard sooner: sentences, and any
 * long sentence broken again at its clause boundaries so no single chunk takes long to
 * synthesize before it can start playing.
 */
private fun splitChunks(text: String): List<String> {
    val out = ArrayList<String>()
    for (sentence in text.split(Regex("(?<=[.!?])\\s+"))) {
        val trimmed = sentence.trim()
        if (trimmed.length <= CHUNK_SOFT_LIMIT) {
            if (trimmed.isNotBlank()) out.add(trimmed)
        } else {
            out.addAll(trimmed.split(Regex("(?<=[,;:])\\s+")).map { it.trim() }.filter { it.isNotBlank() })
        }
    }
    return out.ifEmpty { listOf(text.trim()) }
}

private const val CHUNK_SOFT_LIMIT = 60
