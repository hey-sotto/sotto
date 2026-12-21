// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.voice.macstt

import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Assume.assumeTrue
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import java.io.ByteArrayOutputStream
import java.io.File
import java.util.concurrent.TimeUnit

/**
 * Decodes a stream built by [OggOpusWriter] with `ffmpeg` and `ffprobe` when both are installed on
 * the machine. The real Opus packets come from ffmpeg's own encoder. The test skips when the tools
 * are absent and never fails the build for that.
 */
class OggOpusFfmpegTest {
    @get:Rule
    val folder = TemporaryFolder()

    private fun have(tool: String) =
        runCatching {
            val process = ProcessBuilder(tool, "-version").redirectErrorStream(true).start()
            process.inputStream.readBytes()
            process.waitFor() == 0
        }.getOrDefault(false)

    private fun run(vararg command: String): Pair<Int, String> {
        val process = ProcessBuilder(*command).redirectErrorStream(true).start()
        val output = process.inputStream.readBytes().toString(Charsets.UTF_8)
        check(process.waitFor(60, TimeUnit.SECONDS)) { "tool timed out" }
        return process.exitValue() to output
    }

    /** The audio packets of an Ogg Opus file, skipping the two header pages. Small packets only (no continuation). */
    private fun packetsOf(file: ByteArray): List<ByteArray> {
        val packets = mutableListOf<ByteArray>()
        var pos = 0
        var page = 0
        while (pos < file.size) {
            val segments = file[pos + 26].toInt() and 0xFF
            val lacing = (0 until segments).map { file[pos + 27 + it].toInt() and 0xFF }
            var offset = pos + 27 + segments
            if (page >= 2) {
                for (packet in splitPackets(file, offset, lacing)) packets += packet
            }
            offset += lacing.sum()
            pos = offset
            page++
        }
        return packets
    }

    private fun splitPackets(
        file: ByteArray,
        start: Int,
        lacing: List<Int>,
    ): List<ByteArray> {
        val out = mutableListOf<ByteArray>()
        val current = ByteArrayOutputStream()
        var offset = start
        for (length in lacing) {
            current.write(file, offset, length)
            offset += length
            if (length < 255) {
                out += current.toByteArray()
                current.reset()
            }
        }
        return out
    }

    @Test
    fun ffmpegDecodesTheStreamTheWriterBuiltFromRealOpusPackets() {
        assumeTrue("ffmpeg and ffprobe are not installed", have("ffmpeg") && have("ffprobe"))
        val source = File(folder.root, "source.ogg")
        val (encodeExit, _) =
            run(
                "ffmpeg", "-v", "error", "-y", "-f", "lavfi",
                "-i", "sine=frequency=440:sample_rate=16000:duration=1",
                "-ac", "1", "-c:a", "libopus", "-b:a", "24k", "-frame_duration", "20",
                "-application", "voip", source.path,
            )
        assumeTrue("ffmpeg could not encode Opus", encodeExit == 0)
        val packets = packetsOf(source.readBytes())
        assertTrue("expected about 50 packets, got ${packets.size}", packets.size in 45..60)

        val out = ByteArrayOutputStream()
        val writer = OggOpusWriter(serial = 7, preSkip = 312) { out.write(it) }
        packets.forEach { writer.addPacket(it) }
        writer.close()
        val rebuilt = File(folder.root, "rebuilt.ogg").also { it.writeBytes(out.toByteArray()) }

        val (decodeExit, decodeLog) = run("ffmpeg", "-v", "error", "-i", rebuilt.path, "-f", "null", "-")
        assertEquals("ffmpeg complained: $decodeLog", 0, decodeExit)
        assertEquals("ffmpeg complained: $decodeLog", "", decodeLog.trim())
        val (_, probe) =
            run(
                "ffprobe",
                "-v",
                "error",
                "-show_entries",
                "stream=codec_name,sample_rate,channels",
                "-of",
                "default=nw=1",
                rebuilt.path,
            )
        assertTrue(probe, "codec_name=opus" in probe && "channels=1" in probe)
    }
}
