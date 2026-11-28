// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.chat

import com.doyledit.sotto.fastpath.FakeFastPathHost
import com.doyledit.sotto.fastpath.FastPathCoordinator
import com.doyledit.sotto.fastpath.FastPathFixture
import com.doyledit.sotto.outbox.LocalTurnOutbox
import com.doyledit.sotto.outbox.LocalTurnReply
import com.doyledit.sotto.outbox.LocalTurnRequest
import com.doyledit.sotto.outbox.LocalTurnStore
import com.doyledit.sotto.outbox.LocalTurnTransport
import com.doyledit.sotto.outbox.OutboxSnapshot
import com.doyledit.sotto.projects.StubProjectsClient
import com.doyledit.sotto.session.InMemorySessionStateRepository
import com.doyledit.sotto.tools.ToolOutcome
import com.doyledit.sotto.transport.LinkStatus
import com.doyledit.sotto.transport.LinkStatusSource
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.flow
import kotlinx.coroutines.flow.flowOf
import kotlinx.coroutines.test.StandardTestDispatcher
import kotlinx.coroutines.test.advanceUntilIdle
import kotlinx.coroutines.test.resetMain
import kotlinx.coroutines.test.runTest
import kotlinx.coroutines.test.setMain
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test

/** A phone-handled exchange is queued for the Mac, routed with its conversation. */
@OptIn(ExperimentalCoroutinesApi::class)
class ConversationOutboxViewModelTest {
    private val dispatcher = StandardTestDispatcher()

    @Before
    fun setUp() = Dispatchers.setMain(dispatcher)

    @After
    fun tearDown() = Dispatchers.resetMain()

    private class Memory : LocalTurnStore {
        var snapshot = OutboxSnapshot()

        override fun load() = snapshot

        override fun save(snapshot: OutboxSnapshot) {
            this.snapshot = snapshot
        }

        override fun clear() {
            snapshot = OutboxSnapshot()
        }
    }

    /** The Mac that cannot be reached: every record stays queued so the test can read it. */
    private class DownTransport : LocalTurnTransport {
        var posts = 0

        override suspend fun post(request: LocalTurnRequest): LocalTurnReply {
            posts++
            error("link down")
        }
    }

    private class RoutedClient : ChatCompletionsClient {
        var calls = 0

        override fun stream(
            messages: List<ChatMessage>,
            voice: Boolean,
            turnId: String?,
            binding: ChatBinding?,
        ): Flow<StreamEvent> {
            calls++
            return flow {
                emit(StreamEvent.Routed("proj-1", "chat-1"))
                emit(StreamEvent.Delta("Hi."))
                emit(StreamEvent.Done)
            }
        }
    }

    private class MutableLink(var status: LinkStatus) : LinkStatusSource {
        override fun status(): Flow<LinkStatus> = flowOf(status)
    }

    private val host = FakeFastPathHost()
    private val client = RoutedClient()
    private val transport = DownTransport()
    private val outbox =
        LocalTurnOutbox(
            store = Memory(),
            transport = transport,
            peerId = { "peer-a" },
            appVersion = 1,
            scope = CoroutineScope(SupervisorJob() + dispatcher),
            io = dispatcher,
        )
    private val link = MutableLink(LinkStatus.Online)

    private fun viewModel(origin: ChatOrigin = ChatOrigin.APP) =
        ConversationViewModel(
            client = client,
            projectsClient = StubProjectsClient,
            linkStatusSource = link,
            sessionStore = InMemorySessionStateRepository(),
            fastPath = FastPathCoordinator(FastPathFixture.matcher, FastPathFixture.replies, host),
            outbox = outbox,
            origin = origin,
        )

    private fun ConversationViewModel.say(
        shown: String,
        raw: String?,
        turnId: String = "turn-0001",
    ) {
        onIntent(ConversationIntent.InputChanged(shown))
        onIntent(ConversationIntent.Send(voice = true, turnId = turnId, rawTranscript = raw))
    }

    @Test
    fun aHandledTimerIsQueuedWithItsWordsToolAndTurnId() =
        runTest(dispatcher) {
            val vm = viewModel()
            vm.say("Set a timer for five minutes.", "set a timer for five minutes")
            advanceUntilIdle()

            val queued = outbox.pending().single()
            assertEquals("turn-0001", queued.record.turnId)
            assertEquals("Set a timer for five minutes.", queued.record.user)
            assertEquals("Timer set for five minutes.", queued.record.assistant)
            assertEquals("set_timer", queued.record.tool?.name)
            assertEquals("ok", queued.record.tool?.status)
            assertEquals(false, queued.wake)
            assertEquals("peer-a", queued.peer)
            assertTrue(queued.record.occurredAt > 0)
        }

    @Test
    fun theTimeIsQueuedWithNoTool() =
        runTest(dispatcher) {
            viewModel().say("What time is it?", "what time is it")
            advanceUntilIdle()
            assertNull(outbox.pending().single().record.tool)
        }

    @Test
    fun aFailedActionIsQueuedWithTheStatusTheExecutorReported() =
        runTest(dispatcher) {
            host.outcome = ToolOutcome.Failed("no_alarm_app", "No clock app.")
            viewModel().say("Set a timer for five minutes.", "set a timer for five minutes")
            advanceUntilIdle()

            val tool = outbox.pending().single().record.tool
            assertEquals("error", tool?.status)
            assertEquals("no_alarm_app", tool?.errorCode)
        }

    @Test
    fun aDeclinedTurnQueuesNothing() =
        runTest(dispatcher) {
            viewModel().say("Don't set a timer for five minutes.", "don't set a timer for five minutes")
            advanceUntilIdle()

            assertTrue(outbox.pending().isEmpty())
        }

    @Test
    fun anAmbiguousTurnIdIsReplacedSoTheMacAcceptsTheRecord() =
        runTest(dispatcher) {
            viewModel().say("What time is it?", "what time is it", turnId = "x")
            advanceUntilIdle()
            assertTrue(Regex("^[0-9A-Za-z-]{8,64}$").matches(outbox.pending().single().record.turnId))
        }

    @Test
    fun aHandledExchangeAsksTheFlusherToRun() =
        runTest(dispatcher) {
            viewModel().say("What time is it?", "what time is it")
            advanceUntilIdle()
            assertTrue(transport.posts >= 1)
        }

    @Test
    fun theWakeOverlayMarksItsRecordsAndTwoCommandsShareOneKey() =
        runTest(dispatcher) {
            val vm = viewModel(origin = ChatOrigin.WAKE)
            vm.say("What time is it?", "what time is it", turnId = "turn-0001")
            advanceUntilIdle()
            vm.say("What's my battery?", "what's my battery", turnId = "turn-0002")
            advanceUntilIdle()

            val queued = outbox.pending()
            assertEquals(2, queued.size)
            assertTrue(queued.all { it.wake })
            assertEquals(queued[0].key, queued[1].key)
        }

    @Test
    fun aMacTurnThatBindsTheConversationRewritesTheQueuedRecords() =
        runTest(dispatcher) {
            val vm = viewModel()
            vm.say("What time is it?", "what time is it")
            advanceUntilIdle()
            assertNull(outbox.pending().single().chatId)

            vm.onIntent(ConversationIntent.InputChanged("tell me a joke"))
            vm.onIntent(ConversationIntent.Send())
            advanceUntilIdle()

            val queued = outbox.pending().single()
            assertEquals("chat-1", queued.chatId)
            assertEquals("proj-1", queued.projectId)
        }

    @Test
    fun aNewChatStartsANewKeySoEarlierRecordsKeepTheirChat() =
        runTest(dispatcher) {
            val vm = viewModel()
            vm.say("What time is it?", "what time is it", turnId = "turn-0001")
            advanceUntilIdle()
            vm.onIntent(ConversationIntent.NewChat)
            advanceUntilIdle()

            vm.onIntent(ConversationIntent.InputChanged("tell me a joke"))
            vm.onIntent(ConversationIntent.Send())
            advanceUntilIdle()

            assertNull(outbox.pending().single().chatId)
        }

    @Test
    fun aRecordIsQueuedUnderTheConversationItWasSaidInEvenIfTheOwnerSwitchedAway() =
        runTest(dispatcher) {
            val vm = viewModel()
            host.hold = kotlinx.coroutines.CompletableDeferred()
            vm.say("Set a timer for five minutes.", "set a timer for five minutes")
            advanceUntilIdle()

            vm.onIntent(ConversationIntent.NewChat)
            host.hold?.complete(Unit)
            advanceUntilIdle()

            assertEquals(1, outbox.pending().size)
        }

    @Test
    fun aFinishedMacTurnAsksTheFlusherToRun() =
        runTest(dispatcher) {
            val vm = viewModel()
            vm.say("What time is it?", "what time is it")
            advanceUntilIdle()
            val before = transport.posts

            vm.onIntent(ConversationIntent.InputChanged("tell me a joke"))
            vm.onIntent(ConversationIntent.Send())
            advanceUntilIdle()

            // The record is still queued (the link is down in this test) and the turn's end retried it.
            assertTrue(transport.posts > before)
        }

    @Test
    fun theLinkComingBackAsksTheFlusherToRun() =
        runTest(dispatcher) {
            link.status = LinkStatus.Offline
            val vm = viewModel()
            vm.say("What time is it?", "what time is it")
            advanceUntilIdle()
            val before = transport.posts

            link.status = LinkStatus.Online
            viewModel()
            advanceUntilIdle()

            assertTrue(transport.posts > before)
        }
}
