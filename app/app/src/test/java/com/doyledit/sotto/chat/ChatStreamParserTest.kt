// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.chat

import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * Unit tests for [ChatStreamParser], pinned to the SSE shapes in docs/specs/api.md
 * section 8. Payloads carry only the fields the parser acts on; unknown fields such
 * as `id`, `object`, `created`, and `index` are ignored by the decoder. `model` is read
 * only by [ChatStreamParser.servedModel].
 */
class ChatStreamParserTest {
    @Test
    fun servedModelReadsTheChunkModel() {
        val line = """data: {"model":"gemma4:26b-mlx","choices":[{"delta":{"role":"assistant"}}]}"""
        assertEquals("gemma4:26b-mlx", ChatStreamParser.servedModel(line))
        assertNull(ChatStreamParser.servedModel("data: [DONE]"))
    }

    @Test
    fun servedModelIgnoresABlankOrMissingModel() {
        assertNull(ChatStreamParser.servedModel("""data: {"model":"  ","choices":[{"delta":{"content":"x"}}]}"""))
        assertNull(ChatStreamParser.servedModel("""data: {"choices":[{"delta":{"content":"x"}}]}"""))
        assertNull(ChatStreamParser.servedModel(": ping"))
        assertNull(ChatStreamParser.servedModel("data: not-json"))
    }

    @Test
    fun roleFirstChunkDecodesToRoleStarted() {
        val line = """data: {"choices":[{"delta":{"role":"assistant"}}]}"""
        assertEquals(StreamEvent.RoleStarted, ChatStreamParser.parseLine(line))
    }

    @Test
    fun roleFirstChunkWithEmptyContentIsStillRoleStarted() {
        val line = """data: {"choices":[{"delta":{"role":"assistant","content":""}}]}"""
        assertEquals(StreamEvent.RoleStarted, ChatStreamParser.parseLine(line))
    }

    @Test
    fun contentChunkDecodesToDeltaPreservingWhitespace() {
        val line = """data: {"choices":[{"delta":{"content":" there"}}]}"""
        assertEquals(StreamEvent.Delta(" there"), ChatStreamParser.parseLine(line))
    }

    @Test
    fun terminalChunkDecodesToCompletedWithFinishReason() {
        val line = """data: {"choices":[{"delta":{},"finish_reason":"stop"}]}"""
        assertEquals(StreamEvent.Completed("stop"), ChatStreamParser.parseLine(line))
    }

    @Test
    fun usageOnlyChunkIsIgnored() {
        val line = """data: {"choices":[],"usage":{"total_tokens":15}}"""
        assertNull(ChatStreamParser.parseLine(line))
    }

    @Test
    fun doneSentinelDecodesToDone() {
        assertEquals(StreamEvent.Done, ChatStreamParser.parseLine("data: [DONE]"))
    }

    @Test
    fun errorEnvelopeDecodesToFailed() {
        val line =
            """data: {"error":{"message":"model backend disconnected",""" +
                """"code":"model_backend_unavailable"}}"""
        val event = ChatStreamParser.parseLine(line)
        assertTrue(event is StreamEvent.Failed)
        val failed = event as StreamEvent.Failed
        assertEquals("model backend disconnected", failed.message)
        assertEquals("model_backend_unavailable", failed.code)
    }

    @Test
    fun commentHeartbeatIsIgnored() {
        assertNull(ChatStreamParser.parseLine(": ping"))
    }

    @Test
    fun blankLineIsIgnored() {
        assertNull(ChatStreamParser.parseLine(""))
    }

    @Test
    fun nonChunkJsonPayloadIsIgnored() {
        assertNull(ChatStreamParser.parseLine("""data: not-json"""))
    }

    @Test
    fun concatenatingContentDeltasYieldsFullMessage() {
        val lines =
            listOf(
                """data: {"choices":[{"delta":{"content":"Hello"}}]}""",
                """data: {"choices":[{"delta":{"content":" there"}}]}""",
                """data: {"choices":[{"delta":{"content":" friend"}}]}""",
            )
        val text =
            lines
                .mapNotNull { ChatStreamParser.parseLine(it) }
                .filterIsInstance<StreamEvent.Delta>()
                .joinToString("") { it.content }
        assertEquals("Hello there friend", text)
    }
}
