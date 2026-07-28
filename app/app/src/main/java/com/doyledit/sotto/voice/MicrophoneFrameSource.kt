// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.voice

import android.media.AudioFormat
import android.media.AudioRecord
import android.media.MediaRecorder
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.currentCoroutineContext
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.flow
import kotlinx.coroutines.flow.flowOn
import kotlinx.coroutines.isActive

/**
 * The microphone as a cold flow of 16 kHz mono frames. Collecting opens an [AudioRecord] and
 * cancelling the collection releases it, which is exactly the lifetime the hotword loop wants:
 * [WakeWordListener.pause] cancels the collection and hands the microphone to voice mode, and
 * resuming opens a fresh recorder.
 *
 * The capture source is `VOICE_RECOGNITION`, the same as [OnDeviceDictation], so the platform
 * applies recognition-tuned processing rather than the communication path's aggressive AGC.
 *
 * Arguments:
 *     chunkSamples: Samples read per frame. The default is 100 ms at 16 kHz.
 */
class MicrophoneFrameSource(
    private val chunkSamples: Int = WAKE_READ_CHUNK,
) : AudioFrameSource {
    override fun frames(): Flow<FloatArray> =
        flow {
            val record = openMicrophone()
            try {
                // An AudioRecord can come back uninitialized (another capture holds the mic, or
                // the permission was revoked); recording from it would throw an opaque
                // IllegalStateException deep in the loop instead of here.
                check(record.state == AudioRecord.STATE_INITIALIZED) { "microphone unavailable" }
                record.startRecording()
                val buffer = ShortArray(chunkSamples)
                while (currentCoroutineContext().isActive) {
                    val read = record.read(buffer, 0, buffer.size)
                    if (read <= 0) continue
                    emit(FloatArray(read) { buffer[it] / PCM16_FULL_SCALE })
                }
            } finally {
                // Separate runCatching calls: stop() throws on an uninitialized recorder, and a
                // shared finally would then skip release() and leak the native client.
                runCatching { record.stop() }
                runCatching { record.release() }
            }
        }.flowOn(Dispatchers.IO)

    private fun openMicrophone(): AudioRecord {
        val minBuffer = AudioRecord.getMinBufferSize(WAKE_SAMPLE_RATE, CHANNEL, ENCODING)
        val bufferSize = maxOf(minBuffer, chunkSamples * 2 * BUFFERS)
        return AudioRecord(
            MediaRecorder.AudioSource.VOICE_RECOGNITION,
            WAKE_SAMPLE_RATE,
            CHANNEL,
            ENCODING,
            bufferSize,
        )
    }
}

private const val CHANNEL = AudioFormat.CHANNEL_IN_MONO
private const val ENCODING = AudioFormat.ENCODING_PCM_16BIT
private const val BUFFERS = 4
private const val PCM16_FULL_SCALE = 32_768f

/** 100 ms frames at 16 kHz: the spotter's decode granularity, and cheap to hold. */
private const val WAKE_READ_CHUNK = 1_600
