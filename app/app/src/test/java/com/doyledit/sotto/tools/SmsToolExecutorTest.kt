// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.tools

import com.doyledit.sotto.notify.AlertCenter
import com.doyledit.sotto.notify.RecordingNotifier
import com.doyledit.sotto.notify.SottoAlert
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

    private val mom = ContactEntry("Mom", emptyList(), listOf(ContactNumber("(415) 555-0123", "mobile")))
    private val momTwoNumbers =
        ContactEntry(
            "Mom",
            emptyList(),
            listOf(ContactNumber("415-555-0123", "mobile"), ContactNumber("415-555-0124", "home")),
        )

    @Suppress("LongParameterList")
    private fun executor(
        granted: Boolean = true,
        sender: SmsSender = RecordingSender(),
        contacts: List<ContactEntry> = emptyList(),
        contactsGranted: Boolean = true,
        history: ContactHistory = ContactHistory.NONE,
        assistantHeld: Boolean = true,
    ): SmsToolExecutor =
        SmsToolExecutor(
            permissions = { permission ->
                (granted && permission == SmsToolExecutor.SEND_SMS_PERMISSION) ||
                    (contactsGranted && permission == RecipientResolver.READ_CONTACTS_PERMISSION)
            },
            sender = sender,
            holdsAssistant = { assistantHeld },
            contacts = ContactResolver { contacts },
            history = history,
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
    fun withoutTheAssistantRoleExecuteNeverSends() =
        runBlocking {
            val sender = RecordingSender()
            val outcome = executor(sender = sender, assistantHeld = false).execute("send_sms", textTo("+14155550123"))

            assertEquals(ToolOutcome.Unavailable("assistant_role_required"), outcome)
            assertTrue("a lost assistant role never sends", sender.sent.isEmpty())
        }

    @Test
    fun withoutTheAssistantRolePrepareRefusesSoNoCardIsShown() =
        runBlocking {
            assertEquals(
                ToolPreparation.Unavailable("assistant_role_required"),
                executor(assistantHeld = false, contacts = listOf(mom)).prepare("send_sms", textTo("mom")),
            )
        }

    @Test
    fun aPlatformErrorThatEchoesTheDestinationStaysRawOnThePhone() =
        runBlocking {
            // Local text: the failure notification shows the owner what happened. Only the result
            // sent to the Mac is masked, by the handler.
            val sender = RecordingSender().apply { throwOnSend = IllegalStateException("no route to +14155550123") }

            val outcome = executor(sender = sender).execute("send_sms", textTo("+14155550123")) as ToolOutcome.Failed

            assertEquals("no route to +14155550123", outcome.message)
        }

    @Test
    fun theMacGetsTheMaskedErrorWhileTheLocalAlertKeepsTheRawOne() =
        runTest {
            val notifier = RecordingNotifier()
            val sender = RecordingSender().apply { throwOnSend = IllegalStateException("no route to +14155550123") }
            val alerting =
                AlertingToolExecutor(
                    DeviceToolExecutorRegistry(mapOf("send_sms" to executor(sender = sender))),
                    AlertCenter(notifier),
                )
            val stream = FakeControlStream()
            val snapshot = CapabilitySnapshot(setOf(Capability.SMS), shizuku = false)
            val job =
                launch {
                    ToolInvocationHandler(
                        stream = stream,
                        availability = ToolAvailability.of({ true }, { snapshot }),
                        executor = alerting,
                        prompter = { Decision.APPROVED },
                        elevated = { _, _ -> ElevatedActionDecision.Allow },
                        config = HandlerConfig(ids = { "id" }, now = { 0.0 }),
                    ).run()
                }
            stream.deliver(sendSmsInvoke())
            stream.endInbound()
            job.join()

            assertEquals("no route to [number]", stream.sent().results().single().error?.message)
            val alert = notifier.posted.single() as SottoAlert.ActionFailed
            assertEquals("no route to +14155550123", alert.reason)
        }

    @Test
    fun theConfirmationCardNamesTheContactAsSavedEvenWithANumberInTheName() =
        runBlocking {
            val pizza = ContactEntry("Joe's Pizza 555-0100", emptyList(), listOf(ContactNumber("415-555-0100", "work")))

            val ready = executor(contacts = listOf(pizza)).prepare("send_sms", textTo("joe")) as ToolPreparation.Ready

            assertEquals("Joe's Pizza 555-0100 (work) 4155550100", ready.recipient)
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

    private fun textTo(to: String) =
        buildJsonObject {
            put("to", to)
            put("body", "running 10 late")
        }

    @Test
    fun aContactNameIsResolvedToItsNumberBeforeSending() =
        runBlocking {
            val sender = RecordingSender()
            val outcome = executor(sender = sender, contacts = listOf(mom)).execute("send_sms", textTo("mom"))

            assertTrue(outcome is ToolOutcome.Ok)
            assertEquals(listOf("4155550123" to "running 10 late"), sender.sent)
        }

    @Test
    fun smsWithAmbiguousContactFailsWithChoices() =
        runBlocking {
            val sender = RecordingSender()
            val outcome =
                executor(sender = sender, contacts = listOf(momTwoNumbers)).execute("send_sms", textTo("Mom"))

            val failed = outcome as ToolOutcome.Failed
            assertEquals("ambiguous", failed.code)
            assertTrue(failed.message, failed.message.contains("\"Mom (mobile)\", \"Mom (home)\""))
            assertTrue("an ambiguous recipient is never texted", sender.sent.isEmpty())
        }

    @Test
    fun anUnknownContactIsBadArgumentsTheModelCanSay() =
        runBlocking {
            val sender = RecordingSender()
            val outcome = executor(sender = sender, contacts = listOf(mom)).execute("send_sms", textTo("Grandma"))

            val failed = outcome as ToolOutcome.Failed
            assertEquals("bad_arguments", failed.code)
            assertTrue(failed.message, failed.message.contains("couldn't find \"Grandma\" in your contacts"))
            assertTrue(sender.sent.isEmpty())
        }

    @Test
    fun aNameWithoutContactsAccessFailsButANumberStillSends() =
        runBlocking {
            val sender = RecordingSender()
            val noContacts = executor(sender = sender, contacts = listOf(mom), contactsGranted = false)

            val byName = noContacts.execute("send_sms", textTo("mom")) as ToolOutcome.Failed
            assertEquals("permission_missing", byName.code)
            assertTrue(sender.sent.isEmpty())

            assertTrue(noContacts.execute("send_sms", textTo("+1 415 555 0123")) is ToolOutcome.Ok)
            assertEquals(listOf("+14155550123" to "running 10 late"), sender.sent)
        }

    @Test
    fun prepareFillsInTheNumberAndNamesTheRecipient() =
        runBlocking {
            val ready =
                executor(contacts = listOf(mom)).prepare("send_sms", textTo("Mom")) as ToolPreparation.Ready

            assertEquals(textTo("4155550123"), ready.arguments)
            assertEquals("Mom (mobile) 4155550123", ready.recipient)
        }

    @Test
    fun prepareLeavesAMissingRecipientForExecuteToReportWithoutReadingContacts() =
        runBlocking {
            val args = buildJsonObject { put("body", "hi") }
            val neverRead =
                SmsToolExecutor({ true }, RecordingSender(), { true }, ContactResolver { error("book read") })

            assertEquals(ToolPreparation.Ready(args), neverRead.prepare("send_sms", args))
        }

    @Test
    fun prepareNormalizesANumberSoTheCardAndTheSendAgree() =
        runBlocking {
            val ready = executor().prepare("send_sms", textTo("+1 (415) 555-0123")) as ToolPreparation.Ready

            assertEquals(textTo("+14155550123"), ready.arguments)
            assertEquals("+14155550123", ready.recipient)
        }

    @Test
    fun prepareRefusesWithoutSendSmsPermissionSoNoCardIsShown() =
        runBlocking {
            assertEquals(
                ToolPreparation.Unavailable("permission_missing"),
                executor(granted = false, contacts = listOf(mom)).prepare("send_sms", textTo("mom")),
            )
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

    private fun sendSmsInvoke(to: String = "+14155550123"): ControlMessage.ToolInvoke =
        ControlMessage.ToolInvoke(
            id = "in",
            turnId = "turn_1",
            ts = 0.0,
            invocationId = "call_1",
            tool = "send_sms",
            arguments =
                buildJsonObject {
                    put("to", to)
                    put("body", "running 10 late")
                },
            risk = Risk.HIGH,
            requiresConfirmation = true,
            summary = "Text $to?",
        )

    private fun handler(
        stream: ControlStream,
        prompter: ConfirmationPrompter,
        sender: SmsSender,
        contacts: List<ContactEntry> = emptyList(),
        history: ContactHistory = ContactHistory.NONE,
    ): ToolInvocationHandler {
        val registry =
            DeviceToolExecutorRegistry(
                mapOf("send_sms" to executor(sender = sender, contacts = contacts, history = history)),
            )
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
    fun smsResolvesBeforeTheConfirmationSoTheCardNamesTheNumber() =
        runTest {
            val stream = FakeControlStream()
            val sender = RecordingSender()
            val shown = mutableListOf<ConfirmationRequest>()
            val prompter =
                ConfirmationPrompter { request ->
                    shown.add(request)
                    Decision.APPROVED
                }
            val job = launch { handler(stream, prompter, sender, contacts = listOf(mom)).run() }
            stream.deliver(sendSmsInvoke(to = "Mom"))
            stream.endInbound()
            job.join()

            assertEquals("Mom (mobile) 4155550123", shown.single().recipient)
            assertEquals(ResultStatus.OK, stream.sent().results().single().status)
            assertEquals(listOf("4155550123" to "running 10 late"), sender.sent)
        }

    @Test
    fun smsResolvesBeforeConfirmationSoReadBackNamesTheContact() =
        runTest {
            // The model asked to text "Mom", one contact with one number. The handler resolves her
            // through the real executor before it asks, so the spoken read-back says who will get
            // the text by name, never by number, while the number stays what is actually sent.
            val stream = FakeControlStream()
            val sender = RecordingSender()
            val asked = mutableListOf<ConfirmationRequest>()
            val prompter =
                ConfirmationPrompter { request ->
                    asked.add(request)
                    Decision.APPROVED
                }
            val job = launch { handler(stream, prompter, sender, contacts = listOf(mom)).run() }
            stream.deliver(sendSmsInvoke(to = "Mom"))
            stream.endInbound()
            job.join()

            val readBack = asked.single().readBack
            assertEquals("Text Mom's mobile: running 10 late. Send it, yes or no?", readBack)
            assertFalse("the read-back must not speak the number", "555" in readBack || "0123" in readBack)
            assertEquals("4155550123", asked.single().arguments["to"])
            assertEquals(listOf("4155550123" to "running 10 late"), sender.sent)
        }

    @Test
    fun anAmbiguousContactIsRefusedWithoutShowingACard() =
        runTest {
            val stream = FakeControlStream()
            val sender = RecordingSender()
            var cardsShown = 0
            val prompter =
                ConfirmationPrompter {
                    cardsShown++
                    Decision.APPROVED
                }
            val job = launch { handler(stream, prompter, sender, contacts = listOf(momTwoNumbers)).run() }
            stream.deliver(sendSmsInvoke(to = "Mom"))
            stream.endInbound()
            job.join()

            val result = stream.sent().results().single()
            assertEquals(ResultStatus.ERROR, result.status)
            assertEquals("ambiguous", result.error?.code)
            assertEquals("a question for the model, not a card for the owner", 0, cardsShown)
            assertTrue(sender.sent.isEmpty())
        }

    @Test
    fun aStaleGrantIsRefusedWithoutShowingACard() =
        runTest {
            // The handler's snapshot says SMS is granted but the OS has since revoked it.
            val stream = FakeControlStream()
            val sender = RecordingSender()
            var cardsShown = 0
            val prompter =
                ConfirmationPrompter {
                    cardsShown++
                    Decision.APPROVED
                }
            val registry = DeviceToolExecutorRegistry(mapOf("send_sms" to executor(granted = false, sender = sender)))
            val snapshot = CapabilitySnapshot(setOf(Capability.SMS), shizuku = false)
            val job =
                launch {
                    ToolInvocationHandler(
                        stream = stream,
                        availability = ToolAvailability.of({ true }, { snapshot }),
                        executor = registry,
                        prompter = prompter,
                        elevated = { _, _ -> ElevatedActionDecision.Allow },
                        config = HandlerConfig(ids = { "id" }, now = { 0.0 }),
                    ).run()
                }
            stream.deliver(sendSmsInvoke())
            stream.endInbound()
            job.join()

            assertEquals(ResultStatus.UNAVAILABLE, stream.sent().results().single().status)
            assertEquals(0, cardsShown)
            assertTrue(sender.sent.isEmpty())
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

    private val keyedMom = mom.copy(key = "mom-key")

    @Test
    fun aSentTextCountsTowardTheContactHistory() =
        runBlocking {
            val history = RecordingContactHistory()
            val subject = executor(contacts = listOf(keyedMom), history = history)

            subject.execute("send_sms", textTo("mom"))
            // The handler hands execute the prepared number, which still counts for Mom.
            subject.execute("send_sms", textTo("4155550123"))

            assertEquals(listOf("mom-key", "mom-key"), history.recorded)
        }

    @Test
    fun aTextThatWasNotSentCountsNothing() =
        runBlocking {
            val history = RecordingContactHistory()
            val failing = RecordingSender().apply { throwOnSend = IllegalStateException("no SIM") }

            executor(sender = failing, contacts = listOf(keyedMom), history = history)
                .execute("send_sms", textTo("mom"))
            executor(granted = false, contacts = listOf(keyedMom), history = history)
                .execute("send_sms", textTo("mom"))

            assertTrue(history.recorded.isEmpty())
        }

    @Test
    fun aTextWithoutContactsAccessCountsNothing() =
        runBlocking {
            val history = RecordingContactHistory()

            executor(contacts = listOf(keyedMom), contactsGranted = false, history = history)
                .execute("send_sms", textTo("4155550123"))

            assertTrue(history.recorded.isEmpty())
        }

    @Test
    fun onlyAnApprovedConfirmationCountsAndOnlyOnce() =
        runTest {
            val cases = listOf(Decision.DENIED to emptyList<String>(), Decision.APPROVED to listOf("mom-key"))
            for ((decision, expected) in cases) {
                val stream = FakeControlStream()
                val history = RecordingContactHistory()
                val job = launch { handler(stream, { decision }, RecordingSender(), listOf(keyedMom), history).run() }
                stream.deliver(sendSmsInvoke(to = "Mom"))
                stream.endInbound()
                job.join()

                assertEquals("after $decision", expected, history.recorded)
            }
        }
}
