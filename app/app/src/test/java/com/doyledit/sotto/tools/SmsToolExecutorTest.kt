// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.tools

import com.doyledit.sotto.tools.control.ControlMessage
import com.doyledit.sotto.tools.control.ControlStream
import com.doyledit.sotto.tools.control.Decision
import com.doyledit.sotto.tools.control.ResultStatus
import com.doyledit.sotto.tools.control.Risk
import kotlinx.coroutines.channels.Channel
import kotlinx.coroutines.launch
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import kotlinx.coroutines.test.runTest
import kotlinx.serialization.json.JsonNull
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.put
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * Unit tests for [SmsToolExecutor], the first real phone-side device action (docs/specs/
 * tools.md section 6, `send_sms`). They drive the executor against a fake permission state
 * and a fake [SmsSender] seam, covering: argument parsing of `{to, body}`, the
 * permission-missing `unavailable` path, send failure mapping to `error`, and the
 * confirmation gate through [ToolInvocationHandler] so an approval sends and a denial does not.
 */
class SmsToolExecutorTest {
    private class RecordingSender : SmsSender {
        val sent = mutableListOf<Pair<String, String>>()
        var throwOnSend: Exception? = null

        override fun send(
            destination: String,
            body: String,
        ) {
            throwOnSend?.let { throw it }
            sent.add(destination to body)
        }
    }

    private fun executor(
        granted: Boolean = true,
        sender: SmsSender = RecordingSender(),
    ): SmsToolExecutor =
        SmsToolExecutor(
            permissions = { permission -> granted && permission == SmsToolExecutor.SEND_SMS_PERMISSION },
            sender = sender,
        )

    @Test
    fun validArgumentsSendAndReturnOk() =
        runBlocking {
            val sender = RecordingSender()
            val outcome =
                executor(sender = sender).execute(
                    "send_sms",
                    buildJsonObject {
                        put("to", "+14155550123")
                        put("body", "running 10 late")
                    },
                )

            assertTrue(outcome is ToolOutcome.Ok)
            assertEquals(listOf("+14155550123" to "running 10 late"), sender.sent)
        }

    @Test
    fun missingRecipientIsBadArguments() =
        runBlocking {
            val sender = RecordingSender()
            val outcome = executor(sender = sender).execute("send_sms", buildJsonObject { put("body", "hi") })

            assertTrue(outcome is ToolOutcome.Failed)
            assertEquals("bad_arguments", (outcome as ToolOutcome.Failed).code)
            assertTrue("no SMS is sent on bad arguments", sender.sent.isEmpty())
        }

    @Test
    fun blankRecipientIsBadArguments() =
        runBlocking {
            val outcome =
                executor().execute(
                    "send_sms",
                    buildJsonObject {
                        put("to", "   ")
                        put("body", "hi")
                    },
                )

            assertEquals("bad_arguments", (outcome as ToolOutcome.Failed).code)
        }

    @Test
    fun missingBodyIsBadArguments() =
        runBlocking {
            val outcome = executor().execute("send_sms", buildJsonObject { put("to", "+14155550123") })

            assertEquals("bad_arguments", (outcome as ToolOutcome.Failed).code)
        }

    @Test
    fun blankBodyIsBadArguments() =
        runBlocking {
            val sender = RecordingSender()
            val outcome =
                executor(sender = sender).execute(
                    "send_sms",
                    buildJsonObject {
                        put("to", "+14155550123")
                        put("body", "")
                    },
                )

            assertEquals("bad_arguments", (outcome as ToolOutcome.Failed).code)
            assertTrue("an empty message is never handed to the platform", sender.sent.isEmpty())
        }

    @Test
    fun nonObjectArgumentsAreBadArguments() =
        runBlocking {
            val outcome = executor().execute("send_sms", JsonNull)

            assertEquals("bad_arguments", (outcome as ToolOutcome.Failed).code)
        }

    @Test
    fun permissionMissingResolvesToUnavailable() =
        runBlocking {
            val sender = RecordingSender()
            val outcome =
                executor(granted = false, sender = sender).execute(
                    "send_sms",
                    buildJsonObject {
                        put("to", "+14155550123")
                        put("body", "hi")
                    },
                )

            assertTrue(outcome is ToolOutcome.Unavailable)
            assertEquals("permission_missing", (outcome as ToolOutcome.Unavailable).code)
            assertTrue("a missing permission never sends", sender.sent.isEmpty())
        }

    @Test
    fun sendFailureMapsToError() =
        runBlocking {
            val sender = RecordingSender().apply { throwOnSend = IllegalStateException("no SIM") }
            val outcome =
                executor(sender = sender).execute(
                    "send_sms",
                    buildJsonObject {
                        put("to", "+14155550123")
                        put("body", "hi")
                    },
                )

            assertTrue(outcome is ToolOutcome.Failed)
            assertEquals("send_failed", (outcome as ToolOutcome.Failed).code)
            assertTrue(outcome.message.contains("no SIM"))
        }

    // A minimal in-memory control stream so the confirmation-gate test can drive the executor
    // through the real ToolInvocationHandler exactly as the on-device loop does.
    private class FakeControlStream : ControlStream {
        private val inbound = Channel<ControlMessage>(Channel.UNLIMITED)
        private val lock = Mutex()
        private val frames = mutableListOf<ControlMessage>()

        override suspend fun send(message: ControlMessage) {
            lock.withLock { frames.add(message) }
        }

        override suspend fun receive(): ControlMessage? = inbound.receiveCatching().getOrNull()

        override fun close() = Unit

        suspend fun deliver(message: ControlMessage) = inbound.send(message)

        fun endInbound() = inbound.close()

        suspend fun sent(): List<ControlMessage> = lock.withLock { frames.toList() }
    }

    private fun List<ControlMessage>.results() = filterIsInstance<ControlMessage.ToolResult>()

    private fun sendSmsInvoke(): ControlMessage.ToolInvoke =
        ControlMessage.ToolInvoke(
            id = "in",
            turnId = "turn_1",
            ts = 0.0,
            invocationId = "call_1",
            tool = "send_sms",
            arguments =
                buildJsonObject {
                    put("to", "+14155550123")
                    put("body", "running 10 late")
                },
            risk = Risk.HIGH,
            requiresConfirmation = true,
            summary = "Text +14155550123?",
        )

    private fun handler(
        stream: ControlStream,
        prompter: ConfirmationPrompter,
        sender: SmsSender,
    ): ToolInvocationHandler {
        val registry = DeviceToolExecutorRegistry(mapOf("send_sms" to executor(sender = sender)))
        val snapshot = CapabilitySnapshot(setOf(Capability.SMS), shizuku = false)
        var counter = 0
        return ToolInvocationHandler(
            stream = stream,
            availability = ToolAvailability.of({ true }, { snapshot }),
            executor = registry,
            prompter = prompter,
            elevated = { _, _ -> ElevatedActionDecision.Allow },
            config = HandlerConfig(ids = { "id-${counter++}" }, now = { 0.0 }),
        )
    }

    @Test
    fun approvedConfirmationSendsThroughTheHandler() =
        runTest {
            val stream = FakeControlStream()
            val sender = RecordingSender()
            val job = launch { handler(stream, { Decision.APPROVED }, sender).run() }
            stream.deliver(sendSmsInvoke())
            stream.endInbound()
            job.join()

            assertEquals(ResultStatus.OK, stream.sent().results().single().status)
            assertEquals(listOf("+14155550123" to "running 10 late"), sender.sent)
        }

    @Test
    fun deniedConfirmationDoesNotSend() =
        runTest {
            val stream = FakeControlStream()
            val sender = RecordingSender()
            val job = launch { handler(stream, { Decision.DENIED }, sender).run() }
            stream.deliver(sendSmsInvoke())
            stream.endInbound()
            job.join()

            assertEquals(ResultStatus.DENIED, stream.sent().results().single().status)
            assertTrue("a denied confirmation never sends the SMS", sender.sent.isEmpty())
        }

    @Test
    fun bodyReadAsJsonNullIsBadArgumentsNotTheLiteralNull() =
        runBlocking {
            // Defense against reading a JSON null as the string "null": a null body is a bad
            // argument, not a text message with the literal body "null".
            val sender = RecordingSender()
            val outcome =
                executor(sender = sender).execute(
                    "send_sms",
                    buildJsonObject {
                        put("to", "+14155550123")
                        put("body", JsonNull)
                    },
                )
            assertEquals("bad_arguments", (outcome as ToolOutcome.Failed).code)
            assertFalse("a JSON null body never sends the literal \"null\"", sender.sent.any { it.second == "null" })
        }
}
