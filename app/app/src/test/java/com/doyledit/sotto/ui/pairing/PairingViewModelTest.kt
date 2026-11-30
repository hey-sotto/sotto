// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.ui.pairing

import com.doyledit.sotto.transport.DuplexStream
import com.doyledit.sotto.transport.MacPeerStore
import com.doyledit.sotto.transport.SidecarConnector
import com.doyledit.sotto.transport.SidecarPairingClient
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.test.StandardTestDispatcher
import kotlinx.coroutines.test.advanceUntilIdle
import kotlinx.coroutines.test.resetMain
import kotlinx.coroutines.test.runTest
import kotlinx.coroutines.test.setMain
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import java.io.ByteArrayInputStream
import java.io.ByteArrayOutputStream
import java.io.File

/**
 * Unit tests for [PairingViewModel], focused on the scanned-ticket entry point added
 * with the camera scanner (docs/specs/transport.md section 4.1: the phone scans the
 * Mac's QR rather than the user retyping the ticket).
 *
 * A scan is a completed entry, so it must carry straight into the handshake instead of
 * leaving the user to press Connect on text they never typed.
 */
@OptIn(ExperimentalCoroutinesApi::class)
class PairingViewModelTest {
    @get:Rule
    val temporaryFolder = TemporaryFolder()

    private val dispatcher = StandardTestDispatcher()
    private val io = CountingDispatcher()

    @Before
    fun setUp() {
        Dispatchers.setMain(dispatcher)
    }

    @After
    fun tearDown() {
        Dispatchers.resetMain()
    }

    private class FakeConnector(private val response: String) : SidecarConnector {
        var opened = 0

        override suspend fun open(): DuplexStream {
            opened++
            return DuplexStream(ByteArrayInputStream((response + "\n").toByteArray()), ByteArrayOutputStream())
        }
    }

    /** Answers each open with the next scripted line and records every request written. */
    private class ScriptedConnector(vararg responses: String) : SidecarConnector {
        private val queue = ArrayDeque(responses.toList())
        val requests = mutableListOf<String>()

        override suspend fun open(): DuplexStream {
            val out = ByteArrayOutputStream()
            val line = queue.removeFirstOrNull()
            requests += "open"
            return DuplexStream(
                ByteArrayInputStream(((line ?: "") + (if (line == null) "" else "\n")).toByteArray()),
                object : java.io.OutputStream() {
                    override fun write(b: Int) {
                        out.write(b)
                        requests[requests.lastIndex] = out.toString()
                    }
                },
            )
        }
    }

    private fun macPeerStore(): MacPeerStore = MacPeerStore(File(temporaryFolder.root, "mac-peer.json"))

    private fun viewModel(
        connector: SidecarConnector,
        store: MacPeerStore = macPeerStore(),
    ): PairingViewModel =
        PairingViewModel(
            SidecarPairingClient(connector, ioDispatcher = dispatcher),
            store,
        )

    @Test
    fun aScannedTicketConnectsWithoutAnotherTap() =
        runTest(dispatcher) {
            val connector = FakeConnector(ACCEPTED)
            val model = viewModel(connector)

            model.onTicketScanned(TICKET)
            advanceUntilIdle()

            assertEquals(TICKET, model.state.value.ticket)
            assertEquals(PairingPhase.Confirming, model.state.value.phase)
            assertEquals("481920", model.state.value.sas)
            assertEquals(1, connector.opened)
        }

    @Test
    fun aRepeatedScanDoesNotStartASecondHandshake() =
        runTest(dispatcher) {
            // The analyzer is single-shot, but a re-entered scan must not stack accepts.
            val connector = FakeConnector(ACCEPTED)
            val model = viewModel(connector)

            model.onTicketScanned(TICKET)
            model.onTicketScanned(TICKET)
            advanceUntilIdle()

            assertEquals(1, connector.opened)
        }

    @Test
    fun aRejectedTicketSurfacesTheErrorAndReturnsToEntry() =
        runTest(dispatcher) {
            val connector = FakeConnector(REJECTED)
            val model = viewModel(connector)

            model.onTicketScanned(TICKET)
            advanceUntilIdle()

            assertEquals(PairingPhase.EnterTicket, model.state.value.phase)
            assertNull(model.state.value.sas)
            assertEquals(PairingViewModel.PAIRING_EXPIRED, model.state.value.error)
        }

    @Test
    fun aTicketThatDoesNotDecodeNeverReachesTheSidecar() =
        runTest(dispatcher) {
            // Without a decodable ticket there is no MacPeer to persist, so pairing would
            // commit trust in the sidecar and still leave the phone with no dial target.
            // It has to fail here instead (issue #247: pairing is the only source of one).
            val connector = FakeConnector(ACCEPTED)
            val model = viewModel(connector)

            model.onTicketScanned("not-a-ticket!!")
            advanceUntilIdle()

            assertEquals(PairingPhase.EnterTicket, model.state.value.phase)
            assertEquals(0, connector.opened)
            assertNotNull(model.state.value.error)
        }

    @Test
    fun confirmingTheCodePersistsTheMacToDial() =
        runTest(dispatcher) {
            val store = macPeerStore()
            val model = viewModel(FakeConnector(ACCEPTED), store)

            model.onTicketScanned(TICKET)
            advanceUntilIdle()
            model.confirm(matched = true)
            advanceUntilIdle()

            assertEquals(PairingPhase.Paired, model.state.value.phase)
            assertEquals(TICKET_NODE_ID, store.load()?.nodeId)
            assertEquals(listOf("192.168.50.10:60900"), store.load()?.directAddresses)
        }

    @Test
    fun rejectingTheCodeLeavesThePhoneWithNoMacToDial() =
        runTest(dispatcher) {
            val store = macPeerStore()
            val model = viewModel(FakeConnector(ACCEPTED), store)

            model.onTicketScanned(TICKET)
            advanceUntilIdle()
            model.confirm(matched = false)
            advanceUntilIdle()

            assertEquals(PairingPhase.EnterTicket, model.state.value.phase)
            assertNull(store.load())
        }

    private suspend fun kotlinx.coroutines.test.TestScope.confirming(
        connector: SidecarConnector,
        store: MacPeerStore = macPeerStore(),
    ): PairingViewModel {
        val model = viewModel(connector, store)
        model.onTicketScanned(TICKET)
        advanceUntilIdle()
        return model
    }

    @Test
    fun confirmingShowsTheWaitingPhaseUntilTheMacAnswers() =
        runTest(dispatcher) {
            val model = confirming(ScriptedConnector(ACCEPTED, CONFIRMED))

            model.confirm(matched = true)
            // The call is in flight and nothing has landed: the explicit waiting phase.
            assertEquals(PairingPhase.WaitingForPeer, model.state.value.phase)

            advanceUntilIdle()
            assertEquals(PairingPhase.Paired, model.state.value.phase)
        }

    @Test
    fun aPeerThatRejectsLeavesWaitingWithAPlainMessage() =
        runTest(dispatcher) {
            val store = macPeerStore()
            val model = confirming(ScriptedConnector(ACCEPTED, MISMATCH), store)

            model.confirm(matched = true)
            advanceUntilIdle()

            assertEquals(PairingPhase.Failed, model.state.value.phase)
            assertEquals(PairingViewModel.PEER_DID_NOT_CONFIRM, model.state.value.error)
            assertNull(store.load())
        }

    @Test
    fun aPeerWindowThatEndsReachesUsAsMismatchAndReadsAsATimeoutToo() =
        runTest(dispatcher) {
            // The sidecar maps a silent peer's window end to pairing_mismatch (the peer's expiry
            // timer drops its confirm slot and its run_confirm sends REJECT).
            val model = confirming(ScriptedConnector(ACCEPTED, MISMATCH))

            model.confirm(matched = true)
            advanceUntilIdle()

            assertEquals(PairingPhase.Failed, model.state.value.phase)
            assertEquals(true, model.state.value.error!!.contains("in time"))
        }

    @Test
    fun aLateConfirmAfterOurOwnWindowEndedReadsAsExpired() =
        runTest(dispatcher) {
            val model = confirming(ScriptedConnector(ACCEPTED, BAD_PARAMS))

            model.confirm(matched = true)
            advanceUntilIdle()

            assertEquals(PairingPhase.Failed, model.state.value.phase)
            assertEquals(PairingViewModel.PAIRING_EXPIRED, model.state.value.error)
        }

    @Test
    fun aTransportErrorShowsAFixedPlainLineNotTheRawReason() =
        runTest(dispatcher) {
            // No scripted answer: the sidecar hangs up during pair.confirm.
            val model = confirming(ScriptedConnector(ACCEPTED))

            model.confirm(matched = true)
            advanceUntilIdle()

            assertEquals(PairingPhase.Failed, model.state.value.phase)
            assertEquals(PairingViewModel.MAY_HAVE_FINISHED, model.state.value.error)
        }

    @Test
    fun anAcceptTransportFaultShowsAFixedLineNotTheRawReason() =
        runTest(dispatcher) {
            // The sidecar hangs up during pair.accept: nothing was confirmed, so a plain retry line.
            val model = viewModel(ScriptedConnector())

            model.onTicketScanned(TICKET)
            advanceUntilIdle()

            assertEquals(PairingPhase.EnterTicket, model.state.value.phase)
            assertEquals(PairingViewModel.LOST_CONTACT, model.state.value.error)
        }

    @Test
    fun anUnreachableMacOnAcceptShowsAFixedReachLine() =
        runTest(dispatcher) {
            val model = viewModel(ScriptedConnector(DIAL_TIMEOUT))

            model.onTicketScanned(TICKET)
            advanceUntilIdle()

            assertEquals(PairingPhase.EnterTicket, model.state.value.phase)
            assertEquals(PairingViewModel.COULD_NOT_REACH, model.state.value.error)
        }

    @Test
    fun aNoReturnsToEntryAtOnceSoASecondTapSendsNothing() =
        runTest(dispatcher) {
            val connector = ScriptedConnector(ACCEPTED, MISMATCH)
            val model = confirming(connector)

            model.confirm(matched = false)
            assertEquals(PairingPhase.EnterTicket, model.state.value.phase)
            model.confirm(matched = false)
            model.confirm(matched = true)
            advanceUntilIdle()

            // One accept and one confirm, nothing more.
            assertEquals(2, connector.requests.size)
            assertEquals(PairingPhase.EnterTicket, model.state.value.phase)
        }

    @Test
    fun backIsNotHeldWhileTheRejectCallIsParked() =
        runTest(dispatcher) {
            val parked = ParkedConfirmConnector(ACCEPTED)
            val model =
                PairingViewModel(
                    SidecarPairingClient(parked, ioDispatcher = io),
                    macPeerStore(),
                )
            model.onTicketScanned(TICKET)
            pumpUntil { model.state.value.phase == PairingPhase.Confirming }

            model.confirm(matched = false)
            pumpUntil { parked.confirmWritten.count == 0L }

            // The reject call has not returned, yet the user is free to leave or start again.
            assertEquals(false, model.state.value.leaveBlocked)
            assertEquals(true, model.requestLeave())
            assertEquals(PairingPhase.EnterTicket, model.state.value.phase)
            assertEquals(true, parked.confirmRequest().contains("\"match\":false"))
            // Let the parked call finish on Main before the test ends, or it leaks into the next one.
            parked.answer(MISMATCH)
            awaitIoIdle()
            advanceUntilIdle()
        }

    @Test
    fun aLateRejectResultDoesNotChangeANewAttempt() =
        runTest(dispatcher) {
            val parked = ParkedConfirmConnector(ACCEPTED, ACCEPTED)
            val model =
                PairingViewModel(
                    SidecarPairingClient(parked, ioDispatcher = io),
                    macPeerStore(),
                )
            model.onTicketScanned(TICKET)
            pumpUntil { model.state.value.phase == PairingPhase.Confirming }
            model.confirm(matched = false)
            pumpUntil { parked.confirmWritten.count == 0L }

            // A fresh attempt starts while the old reject is still parked.
            model.onTicketScanned(TICKET)
            pumpUntil { model.state.value.phase == PairingPhase.Confirming }
            assertEquals("481920", model.state.value.sas)

            parked.answer(MISMATCH)
            awaitIoIdle()
            advanceUntilIdle()

            assertEquals(PairingPhase.Confirming, model.state.value.phase)
            assertEquals("481920", model.state.value.sas)
            assertNull(model.state.value.error)
        }

    /**
     * `pair.cancel` after `pair.confirm` retracts nothing, so Back is refused while waiting (the
     * screen sends system Back and the top bar through [PairingViewModel.requestLeave]; that
     * wiring has no UI test, the project has no Compose test setup) and a late answer lands as
     * paired. The confirm read is parked on a real IO thread so the request
     * is really written and the answer really arrives late.
     */
    @Test
    fun backIsRefusedWhileWaitingAndALateAnswerLandsAsPaired() =
        runTest(dispatcher) {
            val store = macPeerStore()
            val parked = ParkedConfirmConnector(ACCEPTED)
            val model =
                PairingViewModel(
                    SidecarPairingClient(parked, ioDispatcher = io),
                    store,
                )
            model.onTicketScanned(TICKET)
            pumpUntil { model.state.value.phase == PairingPhase.Confirming }

            model.confirm(matched = true)
            pumpUntil { parked.confirmWritten.count == 0L }

            assertEquals(PairingPhase.WaitingForPeer, model.state.value.phase)
            assertEquals(true, model.state.value.leaveBlocked)
            assertEquals(false, model.requestLeave())
            assertEquals(true, parked.confirmRequest().contains("\"pair.confirm\""))
            assertEquals(true, parked.confirmRequest().contains("\"match\":true"))

            parked.answer(CONFIRMED)
            pumpUntil { model.state.value.phase == PairingPhase.Paired }

            assertEquals(false, model.state.value.leaveBlocked)
            assertEquals(true, model.requestLeave())
            assertEquals(TICKET_NODE_ID, store.load()?.nodeId)
            assertEquals(false, parked.requests.any { it.contains("pair.cancel") })
        }

    /** Waits until no IO task is in flight, so a late result has been handed to the test dispatcher. */
    private fun kotlinx.coroutines.test.TestScope.awaitIoIdle() = pumpUntil { io.inFlight.get() == 0 }

    private fun kotlinx.coroutines.test.TestScope.pumpUntil(done: () -> Boolean) {
        repeat(500) {
            advanceUntilIdle()
            if (done()) return
            Thread.sleep(10)
        }
        throw AssertionError("condition never reached")
    }

    /**
     * Real IO threads that count tasks in flight. A task ends only after its result has been
     * posted back to the caller's dispatcher, so zero in flight means a late result is queued.
     */
    private class CountingDispatcher : kotlinx.coroutines.CoroutineDispatcher() {
        private val pool = java.util.concurrent.Executors.newCachedThreadPool { Thread(it).apply { isDaemon = true } }
        val inFlight = java.util.concurrent.atomic.AtomicInteger()

        override fun dispatch(
            context: kotlin.coroutines.CoroutineContext,
            block: Runnable,
        ) {
            inFlight.incrementAndGet()
            pool.execute {
                try {
                    block.run()
                } finally {
                    inFlight.decrementAndGet()
                }
            }
        }
    }

    /**
     * The first open answers [first] at once; the second parks its read until [answer] is called;
     * any later open answers the next of [later] at once.
     */
    private class ParkedConfirmConnector(private val first: String, vararg later: String) : SidecarConnector {
        private val laterQueue = ArrayDeque(later.toList())
        val requests = java.util.concurrent.CopyOnWriteArrayList<String>()
        val confirmWritten = java.util.concurrent.CountDownLatch(1)
        private val answers = java.util.concurrent.LinkedBlockingQueue<String>()
        private var opens = 0

        fun answer(line: String) {
            answers.put(line)
        }

        fun confirmRequest(): String = requests.first { it.contains("pair.confirm") }

        override suspend fun open(): DuplexStream {
            val out = ByteArrayOutputStream()
            val index = requests.size
            requests += ""
            val n = opens++
            val input =
                if (n == 0) {
                    ByteArrayInputStream((first + "\n").toByteArray())
                } else if (n >= 2) {
                    ByteArrayInputStream((laterQueue.removeFirst() + "\n").toByteArray())
                } else {
                    object : java.io.InputStream() {
                        private var buffer: ByteArray? = null
                        private var pos = 0

                        override fun read(): Int {
                            if (buffer == null) buffer = (answers.take() + "\n").toByteArray()
                            val b = buffer!!
                            return if (pos < b.size) b[pos++].toInt() and 0xff else -1
                        }
                    }
                }
            return DuplexStream(
                input,
                object : java.io.OutputStream() {
                    override fun write(b: Int) {
                        out.write(b)
                        requests[index] = out.toString()
                    }

                    override fun flush() {
                        if (requests[index].contains("pair.confirm")) confirmWritten.countDown()
                    }
                },
            )
        }
    }

    @Test
    fun tryAgainAfterAFailureReturnsToEntry() =
        runTest(dispatcher) {
            val model = confirming(ScriptedConnector(ACCEPTED, MISMATCH))
            model.confirm(matched = true)
            advanceUntilIdle()

            model.retry()

            assertEquals(PairingPhase.EnterTicket, model.state.value.phase)
            assertNull(model.state.value.error)
            assertEquals("", model.state.value.ticket)
        }

    @Test
    fun rejectingTheCodeIsNotAnErrorEvenWhenTheSidecarAnswersMismatch() =
        runTest(dispatcher) {
            val model = confirming(ScriptedConnector(ACCEPTED, MISMATCH))

            model.confirm(matched = false)
            advanceUntilIdle()

            assertEquals(PairingPhase.EnterTicket, model.state.value.phase)
            assertNull(model.state.value.error)
        }

    private companion object {
        // The same real ticket fixture PairingTicketTest decodes: a truncated one would
        // leave pendingPeer null and quietly hollow out every assertion below.
        const val TICKET =
            "PMRG433EMVPWSZBCHIRDKNRWGBSDKYZYGQ2TOMJWGM4WIZDEMYZWMNRZGIZDMMTGGE4DGZRQHA2DEYLC" +
                "GBRTGNTGGI2DMYTGGFSGKYLFMNSWGN3EHBRGMN3EMURCYITSMVWGC6K7OVZGYIR2EJUHI5DQOM5C6L3S" +
                "MVWGC6JOMV4GC3LQNRSS6IRMEJSGS4TFMN2F6YLEMRZGK43TMVZSEOS3EIYTSMROGE3DQLRVGAXDCMB2" +
                "GYYDSMBQEJOSYITON5XGGZJCHIRDAMBRGEZDEMZTGQ2DKNJWGY3TOIRMEJSXQ4DJOJSXGX3BOQRDUOJZ" +
                "HE4TSOJZHE4TS7I"
        const val TICKET_NODE_ID = "5660d5c84571639dddf3f692262f183f0842ab0c36f246bf1deaecec7d8bf7de"
        const val ACCEPTED = """{"id":"1","ok":true,"result":{"sas":"481920","peer_node_id":"5660d5c8"}}"""
        const val CONFIRMED = """{"id":"1","ok":true,"result":{"trusted_node_id":"5660d5c8"}}"""
        const val MISMATCH =
            """{"id":"1","ok":false,"error":{"code":"pairing_mismatch","message":"the codes did not match"}}"""
        const val REJECTED =
            """{"id":"1","ok":false,"error":{"code":"pairing_expired","message":"pairing window expired"}}"""
        const val DIAL_TIMEOUT =
            """{"id":"1","ok":false,"error":{"code":"dial_timeout","message":"dial timed out"}}"""
        const val BAD_PARAMS =
            """{"id":"1","ok":false,"error":{"code":"bad_params","message":"no pairing is awaiting confirmation"}}"""
    }
}
