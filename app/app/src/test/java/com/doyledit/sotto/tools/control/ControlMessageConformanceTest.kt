// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.tools.control

import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonNull
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import kotlinx.serialization.json.put
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * Conformance tests pinning the Kotlin [ControlMessage] serializer to the same wire contract
 * as `sidecar/src/appctrl.rs` (docs/specs/tools.md section 3). They decode the exact section
 * 3.3 golden frame, round-trip every message type, and assert the lowercase/snake_case wire
 * strings and the "non-ok keeps output/error present as null" rule, so the three
 * implementations (Rust, Python, Kotlin) stay byte-compatible.
 */
class ControlMessageConformanceTest {
    private val json = Json { classDiscriminator = "type" }

    @Test
    fun decodesTheSpecToolInvokeFrame() {
        // The exact frame from tools.md section 3.3.
        val raw =
            """
            {
              "type": "tool.invoke",
              "v": 1,
              "id": "msg_01HZA",
              "turn_id": "turn_01HZ",
              "ts": 1751130000.123,
              "invocation_id": "call_abc123",
              "tool": "send_sms",
              "arguments": { "to": "+14155550123", "body": "running 10 late" },
              "risk": "high",
              "requires_confirmation": true,
              "summary": "Send SMS to +1 415 555 0123: \"running 10 late\""
            }
            """.trimIndent()

        val message = ControlCodec.decode(raw.toByteArray())

        assertTrue(message is ControlMessage.ToolInvoke)
        val invoke = message as ControlMessage.ToolInvoke
        assertEquals("call_abc123", invoke.invocationId)
        assertEquals("send_sms", invoke.tool)
        assertEquals(Risk.HIGH, invoke.risk)
        assertTrue(invoke.requiresConfirmation)
        assertEquals("+14155550123", invoke.arguments.jsonObject["to"]!!.jsonPrimitive.content)

        // The re-encoded frame carries the discriminating tag and tier verbatim.
        val reEncoded = json.parseToJsonElement(ControlCodec.encode(invoke).decodeToString()).jsonObject
        assertEquals("tool.invoke", reEncoded["type"]!!.jsonPrimitive.content)
        assertEquals("high", reEncoded["risk"]!!.jsonPrimitive.content)
    }

    @Test
    fun everyMessageTypeRoundTrips() {
        val messages =
            listOf(
                ControlMessage.ToolInvoke(
                    id = "m1",
                    turnId = "t1",
                    ts = 1.0,
                    invocationId = "call_1",
                    tool = "set_timer",
                    arguments = buildJsonObject { put("duration_seconds", 60) },
                    risk = Risk.LOW,
                    requiresConfirmation = false,
                    summary = "Set a 60s timer",
                ),
                ControlMessage.ToolConfirmRequest(
                    id = "m2",
                    turnId = "t1",
                    ts = 2.0,
                    invocationId = "call_1",
                    prompt = "Send this text?",
                ),
                ControlMessage.ToolConfirmDecision(
                    id = "m3",
                    turnId = "t1",
                    ts = 3.0,
                    invocationId = "call_1",
                    decision = Decision.APPROVED,
                ),
                ControlMessage.ToolResult(
                    id = "m4",
                    turnId = "t1",
                    ts = 4.0,
                    invocationId = "call_1",
                    status = ResultStatus.OK,
                    output = buildJsonObject { put("delivered", true) },
                    error = null,
                ),
                ControlMessage.ToolResult(
                    id = "m5",
                    turnId = "t1",
                    ts = 5.0,
                    invocationId = "call_2",
                    status = ResultStatus.DENIED,
                    output = null,
                    error = ToolError("user_denied", "User declined."),
                ),
                ControlMessage.TurnCancel(id = "m6", turnId = "t1", ts = 6.0, reason = CancelReason.BARGE_IN),
                ControlMessage.CapsReport(
                    id = "m7",
                    ts = 7.0,
                    granted = listOf("sms", "alarms"),
                    shizuku = true,
                ),
            )

        for (message in messages) {
            assertEquals(message, ControlCodec.decode(ControlCodec.encode(message)))
        }
    }

    @Test
    fun cancelReasonAndStatusUseSpecWireStrings() {
        val cancel = ControlMessage.TurnCancel(id = "m", turnId = "t", ts = 1.0, reason = CancelReason.BARGE_IN)
        val cancelJson = json.parseToJsonElement(ControlCodec.encode(cancel).decodeToString()).jsonObject
        assertEquals("barge_in", cancelJson["reason"]!!.jsonPrimitive.content)

        val result =
            ControlMessage.ToolResult(
                id = "m",
                turnId = "t",
                ts = 1.0,
                invocationId = "c",
                status = ResultStatus.UNAVAILABLE,
                output = null,
                error = null,
            )
        val resultJson: JsonObject = json.parseToJsonElement(ControlCodec.encode(result).decodeToString()).jsonObject
        assertEquals("unavailable", resultJson["status"]!!.jsonPrimitive.content)
        // A non-ok result keeps `output`/`error` present as JSON null (section 3.6).
        assertTrue(resultJson.containsKey("output"))
        assertTrue(resultJson.containsKey("error"))
        assertTrue(resultJson["output"] is JsonNull)
        assertTrue(resultJson["error"] is JsonNull)
    }

    @Test
    fun versionDefaultsToOneWhenAbsent() {
        val raw = """{"type":"turn.cancel","id":"m","turn_id":"t","ts":1.0,"reason":"timeout"}"""
        val message = ControlCodec.decode(raw.toByteArray())
        assertTrue(message is ControlMessage.TurnCancel)
        assertEquals(CTRL_PROTOCOL_VERSION, (message as ControlMessage.TurnCancel).v)
    }
}
