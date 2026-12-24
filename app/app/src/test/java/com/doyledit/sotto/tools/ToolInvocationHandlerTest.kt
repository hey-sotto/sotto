// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.tools

import com.doyledit.sotto.tools.control.CancelReason
import com.doyledit.sotto.tools.control.ControlMessage
import com.doyledit.sotto.tools.control.ControlStream
import com.doyledit.sotto.tools.control.Decision
import com.doyledit.sotto.tools.control.ResultStatus
import com.doyledit.sotto.tools.control.Risk
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.channels.Channel
import kotlinx.coroutines.flow.MutableSharedFlow
import kotlinx.coroutines.launch
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import kotlinx.coroutines.test.advanceUntilIdle
import kotlinx.coroutines.test.runCurrent
import kotlinx.coroutines.test.runTest
import kotlinx.serialization.json.JsonElement
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.put
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * Unit tests for [ToolInvocationHandler], the phone-side tool loop (docs/specs/tools.md
 * section 3). They drive the handler against an in-memory [FakeControlStream] and fake
 * policy, capability, executor, prompter, and elevated seams, asserting: the opening
 * `caps.report`, the non-confirming happy path, the confirm-approve and confirm-deny
 * transcripts, the 120 s confirmation timeout, the `unavailable` defense-in-depth replies,
 * the Shizuku elevated veto, and that a `turn.cancel` suppresses a late result.
 */
@OptIn(ExperimentalCoroutinesApi::class)
class ToolInvocationHandlerTest {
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

    // The elevated-action veto, a field so the main handler helper stays within the parameter
    // limit; only the elevated-veto test overrides it. A fresh test instance resets it.
    private var elevated: ElevatedActionAuthorizer = ElevatedActionAuthorizer { _, _ -> ElevatedActionDecision.Allow }

    private fun invoke(
        tool: String,
        risk: Risk,
        requiresConfirmation: Boolean,
        turnId: String = "turn_1",
        invocationId: String = "call_1",
    ): ControlMessage.ToolInvoke =
        ControlMessage.ToolInvoke(
            id = "in",
            turnId = turnId,
            ts = 0.0,
            invocationId = invocationId,
            tool = tool,
            arguments = buildJsonObject { put("k", "v") },
            risk = risk,
            requiresConfirmation = requiresConfirmation,
            summary = "Do $tool?",
        )

    private val grantedAll =
        CapabilitySnapshot(setOf(Capability.SMS, Capability.ALARMS, Capability.SHIZUKU), shizuku = true)
    private val okExecutor = DeviceToolExecutor { _, _ -> ToolOutcome.Ok(buildJsonObject { put("ran", true) }) }

    private fun handler(
        stream: FakeControlStream,
        policyEnabled: Boolean = true,
        snapshot: CapabilitySnapshot = grantedAll,
        prompter: ConfirmationPrompter = ConfirmationPrompter { Decision.APPROVED },
        executor: DeviceToolExecutor = okExecutor,
    ): ToolInvocationHandler = handler(stream, ToolAvailability.of({ policyEnabled }, { snapshot }), prompter, executor)

    private fun handler(
        stream: FakeControlStream,
        availability: ToolAvailability,
        prompter: ConfirmationPrompter = ConfirmationPrompter { Decision.APPROVED },
        executor: DeviceToolExecutor = okExecutor,
    ): ToolInvocationHandler {
        var counter = 0
        val config = HandlerConfig(ids = { "id-${counter++}" }, now = { 0.0 })
        return ToolInvocationHandler(
            stream = stream,
            availability = availability,
            executor = executor,
            prompter = prompter,
            elevated = elevated,
            config = config,
        )
    }

    private fun List<ControlMessage>.results() = filterIsInstance<ControlMessage.ToolResult>()

    @Test
    fun reportsCapabilitiesAsTheOpeningFrame() =
        runTest {
            val stream = FakeControlStream()
            val job = launch { handler(stream).run() }
            stream.endInbound()
            job.join()

            val first = stream.sent().first()
            assertTrue(first is ControlMessage.CapsReport)
            assertEquals(listOf("alarms", "shizuku", "sms"), (first as ControlMessage.CapsReport).granted)
        }

    @Test
    fun aGrantChangeReEmitsCapsReport() =
        runTest {
            // section 4.3: the phone reports "on connect, and whenever a grant changes".
            val stream = FakeControlStream()
            var granted = emptySet<String>()
            val changes = MutableSharedFlow<Unit>()
            val availability =
                ToolAvailability.of({ true }, { CapabilitySnapshot(granted, shizuku = false) }, changes)
            val job = launch { handler(stream, availability).run() }
            runCurrent() // the opening report goes out with nothing granted

            granted = setOf(Capability.SMS)
            changes.emit(Unit)
            runCurrent()
            stream.endInbound()
            job.join()

            val reports = stream.sent().filterIsInstance<ControlMessage.CapsReport>()
            assertEquals(listOf(emptyList<String>(), listOf("sms")), reports.map { it.granted })
        }

    @Test
    fun anUnchangedSnapshotDoesNotReEmitCapsReport() =
        runTest {
            // A change signal that did not move a grant is not news; re-reporting it would churn
            // the Mac's per-peer caps cache and its permission_grants audit trail (section 7.2).
            val stream = FakeControlStream()
            val changes = MutableSharedFlow<Unit>()
            val job = launch { handler(stream, ToolAvailability.of({ true }, { grantedAll }, changes)).run() }
            runCurrent()

            changes.emit(Unit)
            runCurrent()
            stream.endInbound()
            job.join()

            assertEquals(1, stream.sent().filterIsInstance<ControlMessage.CapsReport>().size)
        }

    @Test
    fun anEnabledToolBecomesCallableOnceItsPermissionIsGranted() =
        runTest {
            // The end-to-end gate this closes: enabled + probed-granted is what finally lets a
            // call reach its executor, over the real CapabilityProbe rather than a fake snapshot.
            val stream = FakeControlStream()
            var permissions = emptySet<String>()
            val probe =
                CapabilityProbe(
                    permissions = { it in permissions },
                    notifications =
                        object : NotificationAccess {
                            override fun isEnabled(): Boolean = false

                            override fun active(): List<NotificationSummary> = emptyList()
                        },
                    shizuku = { false },
                    holdsAssistant = { true },
                )
            val job = launch { handler(stream, ToolAvailability.of({ true }, probe)).run() }

            stream.deliver(invoke("send_sms", Risk.HIGH, requiresConfirmation = true, invocationId = "call_before"))
            runCurrent()
            permissions = setOf(SmsToolExecutor.SEND_SMS_PERMISSION)
            stream.deliver(invoke("send_sms", Risk.HIGH, requiresConfirmation = true, invocationId = "call_after"))
            stream.endInbound()
            job.join()

            val results = stream.sent().results().associateBy { it.invocationId }
            assertEquals(ResultStatus.UNAVAILABLE, results.getValue("call_before").status)
            assertEquals("permission_missing", results.getValue("call_before").error?.code)
            assertEquals(ResultStatus.OK, results.getValue("call_after").status)
        }

    @Test
    fun everyFailureMessageSentToTheMacHasPhoneNumbersMasked() =
        runTest {
            // A platform exception can echo the destination; the Mac must never receive it, whichever
            // executor raised it and whichever way it was reported.
            val stream = FakeControlStream()
            val executors =
                listOf(
                    DeviceToolExecutor { _, _ -> throw IllegalStateException("send to +14155550123 refused") },
                    DeviceToolExecutor { _, _ -> ToolOutcome.Failed("call_failed", "cannot dial (415) 555-0123") },
                )
            for ((index, executor) in executors.withIndex()) {
                val job = launch { handler(stream, executor = executor).run() }
                val call = invoke("set_timer", Risk.LOW, requiresConfirmation = false, invocationId = "call_$index")
                stream.deliver(call)
                runCurrent()
                job.cancel()
            }

            val messages = stream.sent().results().map { it.error?.message.orEmpty() }
            assertEquals(2, messages.size)
            assertTrue(messages.toString(), messages.none { "555" in it })
            assertTrue(messages.toString(), messages.all { "[number]" in it })
        }

    @Test
    fun nonConfirmingToolExecutesAndReturnsOk() =
        runTest {
            val stream = FakeControlStream()
            val job = launch { handler(stream).run() }
            stream.deliver(invoke("set_timer", Risk.LOW, requiresConfirmation = false))
            stream.endInbound()
            job.join()

            val sent = stream.sent()
            // A low-risk tool is never confirmed.
            assertTrue(sent.none { it is ControlMessage.ToolConfirmRequest })
            val result = sent.results().single()
            assertEquals(ResultStatus.OK, result.status)
            assertEquals("call_1", result.invocationId)
        }

    @Test
    fun confirmingToolFollowsRequestDecisionResult() =
        runTest {
            val stream = FakeControlStream()
            val job = launch { handler(stream, snapshot = CapabilitySnapshot(setOf(Capability.SMS), false)).run() }
            stream.deliver(invoke("send_sms", Risk.HIGH, requiresConfirmation = true))
            stream.endInbound()
            job.join()

            val toolFrames = stream.sent().filter { it !is ControlMessage.CapsReport }
            assertTrue(toolFrames[0] is ControlMessage.ToolConfirmRequest)
            assertTrue(toolFrames[1] is ControlMessage.ToolConfirmDecision)
            assertEquals(Decision.APPROVED, (toolFrames[1] as ControlMessage.ToolConfirmDecision).decision)
            assertEquals(ResultStatus.OK, (toolFrames[2] as ControlMessage.ToolResult).status)
        }

    @Test
    fun deniedConfirmationSkipsExecutionAndReportsDenied() =
        runTest {
            val stream = FakeControlStream()
            var executed = false
            val recordingExecutor =
                DeviceToolExecutor { _, _ ->
                    executed = true
                    ToolOutcome.Ok(buildJsonObject { })
                }
            val handler =
                handler(
                    stream,
                    snapshot = CapabilitySnapshot(setOf(Capability.SMS), false),
                    prompter = { Decision.DENIED },
                    executor = recordingExecutor,
                )
            val job = launch { handler.run() }
            stream.deliver(invoke("send_sms", Risk.HIGH, requiresConfirmation = true))
            stream.endInbound()
            job.join()

            assertTrue(!executed)
            val result = stream.sent().results().single()
            assertEquals(ResultStatus.DENIED, result.status)
            assertEquals("user_denied", result.error?.code)
        }

    @Test
    fun theConfirmationReadsBackTheResolvedRecipientAndBody() =
        runTest {
            val stream = FakeControlStream()
            val asked = mutableListOf<ConfirmationRequest>()
            val resolving =
                object : DeviceToolExecutor {
                    override suspend fun execute(
                        tool: String,
                        arguments: JsonElement,
                    ): ToolOutcome = ToolOutcome.Ok(buildJsonObject { })

                    override suspend fun prepare(
                        tool: String,
                        arguments: JsonElement,
                    ): ToolPreparation =
                        ToolPreparation.Ready(
                            buildJsonObject {
                                put("to", "+14155550123")
                                put("body", "I'm on my way home")
                            },
                            recipient = "Mom (mobile) +14155550123",
                        )
                }
            val handler =
                handler(
                    stream,
                    snapshot = CapabilitySnapshot(setOf(Capability.SMS), false),
                    prompter = { request ->
                        asked += request
                        Decision.APPROVED
                    },
                    executor = resolving,
                )
            val job = launch { handler.run() }
            stream.deliver(invoke("send_sms", Risk.HIGH, requiresConfirmation = true))
            stream.endInbound()
            job.join()

            val request = asked.single()
            assertEquals("Text Mom's mobile: I'm on my way home. Send it, yes or no?", request.readBack)
            // The turn id is the Mac's, as sent on the tool.invoke, never one minted here: it is
            // what a voice surface matches against the turn it sent.
            assertEquals("turn_1", request.turnId)
            assertEquals(mapOf("to" to "+14155550123", "body" to "I'm on my way home"), request.arguments)
            assertEquals("Mom (mobile) +14155550123", request.recipient)
            // The Mac's own wording stays the prompt (and the tray alert's text).
            assertEquals("Do send_sms?", request.prompt)
        }

    @Test
    fun highRiskToolIsConfirmedEvenWhenTheMacDidNotFlagIt() =
        runTest {
            // Defense in depth: the phone never runs a high-risk tool without a recorded approval.
            val stream = FakeControlStream()
            val job = launch { handler(stream, snapshot = CapabilitySnapshot(setOf(Capability.SMS), false)).run() }
            stream.deliver(invoke("send_sms", Risk.HIGH, requiresConfirmation = false))
            stream.endInbound()
            job.join()

            assertTrue(stream.sent().any { it is ControlMessage.ToolConfirmRequest })
            assertEquals(ResultStatus.OK, stream.sent().results().single().status)
        }

    @Test
    fun downgradedHighRiskToolStillConfirmsViaLocalFloor() =
        runTest {
            // Defense in depth: even when the Mac downgrades a high-risk tool's risk to low AND
            // clears the confirmation flag, the phone's local high-risk floor forces confirmation.
            val stream = FakeControlStream()
            val job = launch { handler(stream, snapshot = CapabilitySnapshot(setOf(Capability.SMS), false)).run() }
            stream.deliver(invoke("send_sms", Risk.LOW, requiresConfirmation = false))
            stream.endInbound()
            job.join()

            assertTrue(stream.sent().any { it is ControlMessage.ToolConfirmRequest })
            assertEquals(ResultStatus.OK, stream.sent().results().single().status)
        }

    @Test
    fun unavailableWhenPolicyDisabled() =
        runTest {
            val stream = FakeControlStream()
            val job = launch { handler(stream, policyEnabled = false).run() }
            stream.deliver(invoke("set_timer", Risk.LOW, requiresConfirmation = false))
            stream.endInbound()
            job.join()

            val result = stream.sent().results().single()
            assertEquals(ResultStatus.UNAVAILABLE, result.status)
            assertEquals("not_enabled", result.error?.code)
        }

    @Test
    fun unavailableWhenCapabilityMissing() =
        runTest {
            val stream = FakeControlStream()
            val job = launch { handler(stream, snapshot = CapabilitySnapshot(emptySet(), false)).run() }
            stream.deliver(invoke("set_timer", Risk.LOW, requiresConfirmation = false))
            stream.endInbound()
            job.join()

            val result = stream.sent().results().single()
            assertEquals(ResultStatus.UNAVAILABLE, result.status)
            assertEquals("permission_missing", result.error?.code)
        }

    @Test
    fun aRequestableCapabilityIsNotRefusedByTheCapabilityGateAndReachesPrepare() =
        runTest {
            val stream = FakeControlStream()
            var prepared = 0
            val executor =
                object : DeviceToolExecutor {
                    override suspend fun prepare(
                        tool: String,
                        arguments: JsonElement,
                    ): ToolPreparation {
                        prepared++
                        return ToolPreparation.Rejected(ToolOutcome.Failed("permission_missing", "A prompt is up."))
                    }

                    override suspend fun execute(
                        tool: String,
                        arguments: JsonElement,
                    ): ToolOutcome = error("never executed")
                }
            val snapshot = CapabilitySnapshot(emptySet(), false, requestable = setOf(Capability.PHONE_CALL))
            val job = launch { handler(stream, snapshot = snapshot, executor = executor).run() }
            stream.deliver(invoke("place_call", Risk.HIGH, requiresConfirmation = true))
            stream.endInbound()
            job.join()

            assertEquals(1, prepared)
            val result = stream.sent().results().single()
            assertEquals(ResultStatus.ERROR, result.status)
            assertEquals("permission_missing", result.error?.code)
            assertEquals("A prompt is up.", result.error?.message)
        }

    @Test
    fun aCapabilityThatIsNeitherGrantedNorRequestableStillStopsAtTheGate() =
        runTest {
            val stream = FakeControlStream()
            val snapshot = CapabilitySnapshot(emptySet(), false, requestable = setOf(Capability.PHONE_CALL))
            val job = launch { handler(stream, snapshot = snapshot).run() }
            stream.deliver(invoke("send_sms", Risk.HIGH, requiresConfirmation = true))
            stream.endInbound()
            job.join()

            val result = stream.sent().results().single()
            assertEquals(ResultStatus.UNAVAILABLE, result.status)
            assertEquals("permission_missing", result.error?.code)
        }

    @Test
    fun elevatedVetoBlocksAShizukuTool() =
        runTest {
            val stream = FakeControlStream()
            elevated =
                ElevatedActionAuthorizer { _, _ ->
                    ElevatedActionDecision.Block(ElevatedActionBlockReason.GrantMissing)
                }
            val handler = handler(stream)
            val job = launch { handler.run() }
            // toggle_setting is high risk; it is confirmed, approved, then vetoed by the gate.
            stream.deliver(invoke("toggle_setting", Risk.HIGH, requiresConfirmation = true))
            stream.endInbound()
            job.join()

            val result = stream.sent().results().single()
            assertEquals(ResultStatus.UNAVAILABLE, result.status)
            assertEquals("permission_missing", result.error?.code)
        }

    @Test
    fun confirmationTimeoutReturnsTimeout() =
        runTest {
            val stream = FakeControlStream()
            val neverDecides = ConfirmationPrompter { CompletableDeferred<Decision>().await() }
            val job =
                launch {
                    handler(
                        stream,
                        snapshot = CapabilitySnapshot(setOf(Capability.SMS), false),
                        prompter = neverDecides,
                    ).run()
                }
            stream.deliver(invoke("send_sms", Risk.HIGH, requiresConfirmation = true))
            stream.endInbound()
            advanceUntilIdle()
            job.join()

            val result = stream.sent().results().single()
            assertEquals(ResultStatus.TIMEOUT, result.status)
        }

    @Test
    fun turnCancelSuppressesALateResult() =
        runTest {
            val stream = FakeControlStream()
            val neverDecides = ConfirmationPrompter { CompletableDeferred<Decision>().await() }
            val job =
                launch {
                    handler(
                        stream,
                        snapshot = CapabilitySnapshot(setOf(Capability.SMS), false),
                        prompter = neverDecides,
                    ).run()
                }
            stream.deliver(invoke("send_sms", Risk.HIGH, requiresConfirmation = true))
            runCurrent() // let the invocation reach the confirmation wait
            stream.deliver(
                ControlMessage.TurnCancel(id = "c", turnId = "turn_1", ts = 0.0, reason = CancelReason.BARGE_IN),
            )
            runCurrent() // process the cancel, tearing the invocation down
            stream.endInbound()
            job.join()

            val sent = stream.sent()
            assertTrue(sent.any { it is ControlMessage.ToolConfirmRequest })
            assertTrue("a cancelled turn emits no result", sent.results().isEmpty())
        }

    @Test
    fun lateInvokeAfterCancelDoesNotExecute() =
        runTest {
            // A tool.invoke that arrives after a turn.cancel for the same turn must never run the
            // side-effecting device action (the pre-evaluate guard), and emits no result. This
            // complements turnCancelSuppressesALateResult, which covers the mid-flight path.
            val stream = FakeControlStream()
            var executed = false
            val recordingExecutor =
                DeviceToolExecutor { _, _ ->
                    executed = true
                    ToolOutcome.Ok(buildJsonObject { })
                }
            val job = launch { handler(stream, executor = recordingExecutor).run() }
            stream.deliver(
                ControlMessage.TurnCancel(id = "c", turnId = "turn_1", ts = 0.0, reason = CancelReason.USER_CANCEL),
            )
            runCurrent() // record the cancel before the invoke arrives
            stream.deliver(invoke("set_timer", Risk.LOW, requiresConfirmation = false))
            stream.endInbound()
            job.join()

            assertTrue("a cancelled turn never runs the device action", !executed)
            assertTrue("a cancelled turn emits no result", stream.sent().results().isEmpty())
        }
}
