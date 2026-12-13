// SPDX-License-Identifier: AGPL-3.0-only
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

    @Test
    fun parseLineDecodesAnActivityEvent() {
        val line =
            """data: {"object":"sotto.activity","item":{"id":"tool_0_0","kind":"tool","state":"running",""" +
                """"label":"Searching the web","tool":"web_search","started_at":1797125800.12,""" +
                """"ended_at":null,"summary":null,"detail":null}}"""
        val expected =
            ActivityItem(
                id = "tool_0_0",
                kind = ActivityKind.Tool,
                state = ActivityState.Running,
                label = "Searching the web",
                tool = "web_search",
                startedAt = 1797125800.12,
            )
        assertEquals(StreamEvent.Activity(expected), ChatStreamParser.parseLine(line))
    }

    @Test
    fun parseLineDecodesASettledActivityEvent() {
        val line =
            """data: {"object":"sotto.activity","item":{"id":"ctx_notes","kind":"context","state":"done",""" +
                """"label":"Used project notes","started_at":1.5,"ended_at":2.5,""" +
                """"summary":"3 notes","detail":"the notes"}}"""
        val event = ChatStreamParser.parseLine(line) as StreamEvent.Activity
        assertEquals(ActivityKind.Context, event.item.kind)
        assertEquals(ActivityState.Done, event.item.state)
        assertEquals(2.5, event.item.endedAt)
        assertEquals("3 notes", event.item.summary)
        assertEquals("the notes", event.item.detail)
    }

    @Test
    fun servedModelIgnoresAnActivityEvent() {
        val line =
            """data: {"object":"sotto.activity","model":"test-model:1b","item":{"id":"a","kind":"tool",""" +
                """"state":"done","label":"x"}}"""
        assertNull(ChatStreamParser.servedModel(line))
    }

    @Test
    fun unknownKindAndStateDecodeToUnknownNotNull() {
        val line =
            """data: {"object":"sotto.activity","item":{"id":"a","kind":"hologram","state":"levitating",""" +
                """"label":"x"}}"""
        val item = (ChatStreamParser.parseLine(line) as StreamEvent.Activity).item
        assertEquals(ActivityKind.Unknown, item.kind)
        assertEquals(ActivityState.Unknown, item.state)
    }

    @Test
    fun anActivityEventMissingItsIdIsIgnored() {
        assertNull(
            ChatStreamParser.parseLine(
                """data: {"object":"sotto.activity","item":{"kind":"tool","state":"done","label":"x"}}""",
            ),
        )
        assertNull(
            ChatStreamParser.parseLine(
                """data: {"object":"sotto.activity","item":{"id":"a","kind":"tool","state":"done"}}""",
            ),
        )
        assertNull(ChatStreamParser.parseLine("""data: {"object":"sotto.activity","item":"nope"}"""))
        assertNull(ChatStreamParser.parseLine("""data: {"object":"sotto.activity"}"""))
    }

    @Test
    fun anActivityEventDoesNotDisturbChunkParsing() {
        val activity = """data: {"object":"sotto.activity","item":{"kind":"tool"}}"""
        assertNull(ChatStreamParser.parseLine(activity))
        val content = """data: {"choices":[{"delta":{"content":"hi"}}]}"""
        assertEquals(StreamEvent.Delta("hi"), ChatStreamParser.parseLine(content))
    }

    @Test
    fun aContentDeltaQuotingTheActivityObjectStillParsesAsDelta() {
        val line =
            """data: {"object":"chat.completion.chunk","choices":[{"delta":{"content":""" +
                """"the literal sotto.activity tag"}}]}"""
        assertEquals(StreamEvent.Delta("the literal sotto.activity tag"), ChatStreamParser.parseLine(line))
    }
}
