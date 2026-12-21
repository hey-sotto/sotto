// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.voice.macstt

import kotlinx.coroutines.delay
import java.io.IOException

internal const val MAC_OK_BODY =
    """{"task":"transcribe","duration":1.5,"text":"Text Tom, how are you?","segments":[]}"""

/** A scripted upload stream: records writes, answers after [finishDelayMs]. */
internal class ScriptedStream(private val transport: ScriptedTransport) : UploadStream {
    var finished = false
    var aborted = false

    override suspend fun write(chunk: ByteArray) {
        if (transport.failWrites) throw IOException("link dropped")
        transport.bytesWritten += chunk.size
    }

    override suspend fun finish(): UploadReply {
        finished = true
        delay(transport.finishDelayMs)
        return transport.reply
    }

    override fun abort() {
        aborted = true
    }
}

/** A scripted transport; every opened stream is kept so a test can prove each was closed. */
internal class ScriptedTransport(
    var reply: UploadReply = UploadReply(200, MAC_OK_BODY, responseLatencyMillis = 31),
    var finishDelayMs: Long = 0,
    var failWrites: Boolean = false,
    override var lastSetupMillis: Long? = 20,
) : UploadTransport {
    var opens = 0
    var bytesWritten = 0
    val streams = mutableListOf<ScriptedStream>()

    override suspend fun open(contentType: String): UploadStream {
        opens++
        return ScriptedStream(this).also { streams += it }
    }
}

/** An encoder that turns each frame into one byte, so a test can count what was offered. */
internal class CountingEncoder : MacUploadEncoder {
    override val contentType: String = "audio/L16; rate=16000; channels=1"
    var frames = 0
    var released = false

    override fun encode(samples: FloatArray): List<ByteArray> {
        frames++
        return listOf(byteArrayOf(1))
    }

    override fun finish(): List<ByteArray> = emptyList()

    override fun release() {
        released = true
    }
}

internal class FakePolicy(var on: Boolean) : MacTranscriptionPolicy {
    override fun enabled(): Boolean = on
}

internal class FakeHealthProbe(var next: LinkHealth?) : LinkHealthProbe {
    var calls = 0

    override suspend fun check(): LinkHealth? {
        calls++
        return next
    }
}
