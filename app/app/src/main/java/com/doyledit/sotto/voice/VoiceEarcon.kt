// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.voice

import android.media.AudioAttributes
import android.media.AudioFormat
import android.media.AudioTrack
import android.util.Log
import kotlin.math.PI
import kotlin.math.cos
import kotlin.math.sin

/**
 * A short "I'm listening" chime played the instant the microphone goes hot (issue #388 follow-up).
 * A spotted wake opens the overlay with a load delay before capture actually starts, so without a
 * cue the user cannot tell when Sotto can hear them. This is that cue: two quick ascending notes
 * with a soft envelope, synthesized on the fly (no bundled asset).
 *
 * It is routed as [AudioAttributes.USAGE_ASSISTANT], the same path Sotto's spoken replies use, so
 * it is audible wherever the reply is (a sonification usage rides the notification volume, which is
 * routinely low or ducked, and was inaudible in testing). Playback runs on its own short-lived
 * thread that holds the track for the whole clip and releases it after, so nothing garbage-collects
 * the track mid-play. It is intentionally brief and non-vocal so the live recognizer does not
 * transcribe it as speech.
 */
object VoiceEarcon {
    private val pcm: ShortArray by lazy { synthesize(NOTES) }
    private val donePcm: ShortArray by lazy { synthesize(DONE_NOTES) }

    private fun durationMs(clip: ShortArray): Long = (clip.size * 1_000L / SAMPLE_RATE) + TAIL_MS

    /** Play the listening chime once. Best-effort: a playback failure must never break a turn. */
    fun playListening() = playAsync { play(pcm) }

    /** A single soft note: a phone command that needs no spoken answer (a media key) worked. */
    fun playDone() = playAsync { play(donePcm) }

    private fun playAsync(clip: () -> Unit) {
        Thread {
            @Suppress("TooGenericExceptionCaught")
            try {
                clip()
            } catch (error: Exception) {
                Log.w(TAG, "earcon failed", error)
            }
        }.apply {
            isDaemon = true
            name = "sotto-earcon"
            start()
        }
    }

    private fun play(pcm: ShortArray) {
        val track =
            AudioTrack.Builder()
                .setAudioAttributes(
                    AudioAttributes.Builder()
                        .setUsage(AudioAttributes.USAGE_ASSISTANT)
                        .setContentType(AudioAttributes.CONTENT_TYPE_SONIFICATION)
                        .build(),
                ).setAudioFormat(
                    AudioFormat.Builder()
                        .setSampleRate(SAMPLE_RATE)
                        .setChannelMask(AudioFormat.CHANNEL_OUT_MONO)
                        .setEncoding(AudioFormat.ENCODING_PCM_16BIT)
                        .build(),
                ).setBufferSizeInBytes(pcm.size * 2)
                .setTransferMode(AudioTrack.MODE_STATIC)
                .build()
        Log.i(TAG, "earcon play (${pcm.size} samples)")
        track.write(pcm, 0, pcm.size)
        track.play()
        // Hold the track for the whole clip; releasing (or GC'ing) it early cuts the sound off.
        Thread.sleep(durationMs(pcm))
        track.runCatching {
            stop()
            release()
        }
    }

    /** Two ascending notes with a short attack and decay, clicks avoided by the envelope. */
    private fun synthesize(notes: FloatArray): ShortArray {
        val samplesPerNote = SAMPLE_RATE * NOTE_MS / 1_000
        val out = ShortArray(samplesPerNote * notes.size)
        var i = 0
        for (freq in notes) {
            for (n in 0 until samplesPerNote) {
                val t = n.toFloat() / SAMPLE_RATE
                val env = envelope(n, samplesPerNote)
                val value = sin(2.0 * PI * freq * t).toFloat() * env * AMPLITUDE
                out[i++] = (value * Short.MAX_VALUE).toInt().toShort()
            }
        }
        return out
    }

    /**
     * A raised-cosine (Hann) window over the whole note: the tone swells in and fades out
     * with no hard edges, so it reads as a soft "bloop" rather than a hard beep. Linear
     * fades with a flat, loud sustain (the first cut) were what made it grating.
     */
    private fun envelope(
        n: Int,
        total: Int,
    ): Float {
        if (total <= 1) return 0f
        return 0.5f * (1f - cos(2.0 * PI * n / (total - 1)).toFloat())
    }

    private const val TAG = "SottoEarcon"
    private const val SAMPLE_RATE = 44_100
    private const val NOTE_MS = 90
    private const val TAIL_MS = 60L

    // Two soft, low notes rising a gentle major third (C5 -> E5): warm and clearly present
    // without being piercing. Kept well below the old A5/E6 so it does not cut.
    private val NOTES = floatArrayOf(523.25f, 659.25f)
    private val DONE_NOTES = floatArrayOf(783.99f)
    private const val AMPLITUDE = 0.22f
}
