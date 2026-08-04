// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.voice

import android.media.AudioAttributes
import android.media.AudioFormat
import android.media.AudioTrack
import android.util.Log
import kotlin.math.PI
import kotlin.math.min
import kotlin.math.sin

/**
 * A short "I'm listening" chime played the instant the microphone goes hot (issue #388 follow-up).
 * A spotted wake opens the overlay with a load delay before capture actually starts, so without a
 * cue the user cannot tell when Sotto can hear them. This is that cue: two quick ascending notes
 * with a soft envelope, synthesized on the fly (no bundled asset) and routed as assistant
 * sonification.
 *
 * It is intentionally brief and non-vocal so the recognizer, which is live when it plays, does not
 * transcribe it as speech.
 */
object VoiceEarcon {
    private val pcm: ShortArray by lazy { synthesize() }

    /** Play the listening chime once. Best-effort: a playback failure must never break a turn. */
    @Suppress("TooGenericExceptionCaught")
    fun playListening() {
        try {
            val track =
                AudioTrack.Builder()
                    .setAudioAttributes(
                        AudioAttributes.Builder()
                            .setUsage(AudioAttributes.USAGE_ASSISTANCE_SONIFICATION)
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
            track.write(pcm, 0, pcm.size)
            track.setNotificationMarkerPosition(pcm.size)
            track.setPlaybackPositionUpdateListener(
                object : AudioTrack.OnPlaybackPositionUpdateListener {
                    override fun onMarkerReached(t: AudioTrack) {
                        t.runCatching {
                            stop()
                            release()
                        }
                    }

                    override fun onPeriodicNotification(t: AudioTrack) = Unit
                },
            )
            track.play()
        } catch (error: Exception) {
            Log.w(TAG, "earcon failed", error)
        }
    }

    /** Two ascending notes with a short attack and decay, clicks avoided by the envelope. */
    private fun synthesize(): ShortArray {
        val samplesPerNote = SAMPLE_RATE * NOTE_MS / 1_000
        val out = ShortArray(samplesPerNote * NOTES.size)
        var i = 0
        for (freq in NOTES) {
            for (n in 0 until samplesPerNote) {
                val t = n.toFloat() / SAMPLE_RATE
                val env = envelope(n, samplesPerNote)
                val value = sin(2.0 * PI * freq * t).toFloat() * env * AMPLITUDE
                out[i++] = (value * Short.MAX_VALUE).toInt().toShort()
            }
        }
        return out
    }

    /** Linear attack over the first [FADE_SAMPLES] and decay over the last, flat between. */
    private fun envelope(
        n: Int,
        total: Int,
    ): Float {
        val attack = min(1f, n.toFloat() / FADE_SAMPLES)
        val decay = min(1f, (total - n).toFloat() / FADE_SAMPLES)
        return min(attack, decay)
    }

    private const val TAG = "SottoEarcon"
    private const val SAMPLE_RATE = 44_100
    private const val NOTE_MS = 90

    // A gentle rising major-third-ish pair (E6 -> A6), read as a friendly "ready" cue.
    private val NOTES = floatArrayOf(1_318.5f, 1_760.0f)
    private const val AMPLITUDE = 0.35f
    private const val FADE_SAMPLES = 400
}
