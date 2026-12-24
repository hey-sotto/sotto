// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.voice.macstt

import android.media.MediaCodec
import android.media.MediaCodecInfo
import android.media.MediaCodecList
import android.media.MediaFormat
import java.nio.ByteBuffer
import java.nio.ByteOrder

/**
 * The platform Opus encoder (`audio/opus` through `MediaCodec`): 16 kHz mono, 24 kbps VBR, the
 * codec's own 20 ms frames. It runs in synchronous mode and blocks up to 10 ms per input buffer,
 * so a capture drives it from its encode worker (`UploadingMacTranscriber`), never the audio thread.
 * It throws on a codec fault; the caller treats that as a failed upload.
 *
 * Not testable on the JVM; `MediaCodecOpusEncoderInstrumentedTest` round-trips a sine on a device.
 *
 * DTX is not requested: `MediaFormat` has no public key for it, so the platform encoder is
 * assumed to send every frame. The Mac's speculative-decode rule then uses its RMS test
 * (`docs/specs/audio.md` section 12.3). Whether GrapheneOS ships this encoder is unverified;
 * [isAvailable] and the selector's self-test decide at run time and PCM16 is the fallback.
 *
 * Throws from the constructor when the platform has no Opus encoder.
 */
class MediaCodecOpusEncoder : OpusPacketEncoder {
    private val codec: MediaCodec = MediaCodec.createEncoderByType(MediaFormat.MIMETYPE_AUDIO_OPUS)
    private val info = MediaCodec.BufferInfo()
    private var samplesQueued = 0L
    private var released = false

    override var preSkip: Int = OggOpusWriter.DEFAULT_PRE_SKIP
        private set

    init {
        try {
            codec.configure(format(), null, null, MediaCodec.CONFIGURE_FLAG_ENCODE)
            codec.start()
        } catch (failure: IllegalStateException) {
            codec.release()
            throw failure
        } catch (failure: IllegalArgumentException) {
            codec.release()
            throw failure
        }
    }

    override fun encode(pcm: ShortArray): List<ByteArray> {
        val out = ArrayList<ByteArray>()
        var offset = 0
        while (offset < pcm.size) {
            val index = codec.dequeueInputBuffer(INPUT_TIMEOUT_US)
            if (index < 0) {
                drain(out, untilEnd = false)
                continue
            }
            val buffer = checkNotNull(codec.getInputBuffer(index))
            buffer.clear()
            val count = minOf(pcm.size - offset, buffer.capacity() / BYTES_PER_SAMPLE)
            val bytes = buffer.order(ByteOrder.LITTLE_ENDIAN)
            for (i in 0 until count) bytes.putShort(pcm[offset + i])
            codec.queueInputBuffer(index, 0, count * BYTES_PER_SAMPLE, presentationUs(), 0)
            samplesQueued += count
            offset += count
            drain(out, untilEnd = false)
        }
        return out
    }

    override fun finish(): List<ByteArray> {
        val out = ArrayList<ByteArray>()
        var queued = false
        val deadline = System.nanoTime() + FINISH_TIMEOUT_NS
        while (!queued && System.nanoTime() < deadline) {
            val index = codec.dequeueInputBuffer(INPUT_TIMEOUT_US)
            if (index >= 0) {
                codec.queueInputBuffer(index, 0, 0, presentationUs(), MediaCodec.BUFFER_FLAG_END_OF_STREAM)
                queued = true
            } else {
                drain(out, untilEnd = false)
            }
        }
        if (queued) drain(out, untilEnd = true)
        return out
    }

    override fun release() {
        if (released) return
        released = true
        runCatching { codec.stop() }
        runCatching { codec.release() }
    }

    private fun drain(
        out: MutableList<ByteArray>,
        untilEnd: Boolean,
    ) {
        val deadline = System.nanoTime() + FINISH_TIMEOUT_NS
        while (true) {
            val index = codec.dequeueOutputBuffer(info, if (untilEnd) OUTPUT_WAIT_US else 0)
            when {
                index == MediaCodec.INFO_TRY_AGAIN_LATER -> if (!untilEnd || System.nanoTime() > deadline) return
                index < 0 -> Unit
                else -> {
                    val buffer = codec.getOutputBuffer(index)
                    if (buffer != null && info.size > 0) accept(buffer, out)
                    val ended = info.flags and MediaCodec.BUFFER_FLAG_END_OF_STREAM != 0
                    codec.releaseOutputBuffer(index, false)
                    if (ended) return
                }
            }
        }
    }

    private fun accept(
        buffer: ByteBuffer,
        out: MutableList<ByteArray>,
    ) {
        buffer.position(info.offset)
        buffer.limit(info.offset + info.size)
        val bytes = ByteArray(info.size).also { buffer.get(it) }
        if (info.flags and MediaCodec.BUFFER_FLAG_CODEC_CONFIG != 0) {
            // The platform emits the OpusHead first, then the codec delay and pre-roll as longs.
            // Only the head's pre-skip matters here.
            if (bytes.size >= HEAD_PRE_SKIP_END && String(bytes, 0, HEAD_MAGIC_SIZE, Charsets.US_ASCII) == "OpusHead") {
                val low = bytes[HEAD_PRE_SKIP_OFFSET].toInt() and BYTE_MASK
                val high = bytes[HEAD_PRE_SKIP_OFFSET + 1].toInt() and BYTE_MASK
                preSkip = low or (high shl BYTE_BITS)
            }
        } else {
            out += bytes
        }
    }

    private fun presentationUs() = samplesQueued * MICROS_PER_SECOND / SAMPLE_RATE

    companion object {
        private const val SAMPLE_RATE = 16_000
        private const val BITRATE = 24_000
        private const val COMPLEXITY = 10
        private const val BYTES_PER_SAMPLE = 2
        private const val INPUT_TIMEOUT_US = 10_000L
        private const val OUTPUT_WAIT_US = 10_000L
        private const val FINISH_TIMEOUT_NS = 2_000_000_000L
        private const val MICROS_PER_SECOND = 1_000_000L
        private const val HEAD_MAGIC_SIZE = 8
        private const val HEAD_PRE_SKIP_OFFSET = 10
        private const val HEAD_PRE_SKIP_END = 12
        private const val BYTE_MASK = 0xFF
        private const val BYTE_BITS = 8

        private fun format(): MediaFormat =
            MediaFormat.createAudioFormat(MediaFormat.MIMETYPE_AUDIO_OPUS, SAMPLE_RATE, 1).apply {
                setInteger(MediaFormat.KEY_BIT_RATE, BITRATE)
                setInteger(MediaFormat.KEY_BITRATE_MODE, MediaCodecInfo.EncoderCapabilities.BITRATE_MODE_VBR)
                setInteger(MediaFormat.KEY_COMPLEXITY, COMPLEXITY)
            }

        /** True when the platform lists an Opus encoder for the uplink format. Cheap; does not open a codec. */
        fun isAvailable(): Boolean =
            runCatching {
                MediaCodecList(MediaCodecList.REGULAR_CODECS).findEncoderForFormat(format()) != null
            }.getOrDefault(false)
    }
}
