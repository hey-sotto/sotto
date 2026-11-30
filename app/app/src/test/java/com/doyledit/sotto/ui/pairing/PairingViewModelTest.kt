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
            assertEquals("pairing window expired", model.state.value.error)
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
            assertEquals(listOf("192.0.2.11:60900"), store.load()?.directAddresses)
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
    fun anExpiredWindowLeavesWaitingWithAPlainMessage() =
        runTest(dispatcher) {
            val model = confirming(ScriptedConnector(ACCEPTED, REJECTED))

            model.confirm(matched = true)
            advanceUntilIdle()

            assertEquals(PairingPhase.Failed, model.state.value.phase)
            assertEquals(PairingViewModel.PAIRING_EXPIRED, model.state.value.error)
        }

    @Test
    fun aTransportErrorLeavesWaitingWithTheReason() =
        runTest(dispatcher) {
            // No scripted answer: the sidecar hangs up during pair.confirm.
            val model = confirming(ScriptedConnector(ACCEPTED))

            model.confirm(matched = true)
            advanceUntilIdle()

            assertEquals(PairingPhase.Failed, model.state.value.phase)
            assertEquals("sidecar closed the connection during pair.confirm", model.state.value.error)
        }

    @Test
    fun cancelWhileWaitingAbortsThePairingAndALateAnswerDoesNotRevertIt() =
        runTest(dispatcher) {
            val store = macPeerStore()
            val connector = ScriptedConnector(ACCEPTED, CONFIRMED, CANCELLED)
            val model = confirming(connector, store)

            model.confirm(matched = true)
            model.cancelWaiting()
            advanceUntilIdle()

            assertEquals(PairingPhase.EnterTicket, model.state.value.phase)
            assertNull(model.state.value.error)
            assertNull(store.load())
            assertEquals(true, connector.requests.any { it.contains("pair.cancel") })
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
                "MVWGC6JOMV4GC3LQNRSS6IRMEJSGS4TFMN2F6YLEMRZGK43TMVZSEOS3EIYTSMROGAXDELRRGE5DMMBZ" +
                "GAYCEXJMEJXG63TDMURDUIRQGAYTCMRSGMZTINBVGU3DMNZXEIWCEZLYOBUXEZLTL5QXIIR2HE4TS" +
                "HE4TSOJZHE4X2"
        const val TICKET_NODE_ID = "5660d5c84571639dddf3f692262f183f0842ab0c36f246bf1deaecec7d8bf7de"
        const val ACCEPTED = """{"id":"1","ok":true,"result":{"sas":"481920","peer_node_id":"5660d5c8"}}"""
        const val CONFIRMED = """{"id":"1","ok":true,"result":{"trusted_node_id":"5660d5c8"}}"""
        const val CANCELLED = """{"id":"1","ok":true,"result":{"cancelled":true}}"""
        const val MISMATCH =
            """{"id":"1","ok":false,"error":{"code":"pairing_mismatch","message":"the codes did not match"}}"""
        const val REJECTED =
            """{"id":"1","ok":false,"error":{"code":"pairing_expired","message":"pairing window expired"}}"""
    }
}
