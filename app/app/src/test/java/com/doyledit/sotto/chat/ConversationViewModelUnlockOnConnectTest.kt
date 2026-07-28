// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.chat

import com.doyledit.sotto.projects.StubProjectsClient
import com.doyledit.sotto.session.InMemorySessionStateRepository
import com.doyledit.sotto.transport.LinkStatus
import com.doyledit.sotto.transport.LinkStatusSource
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.flowOf
import kotlinx.coroutines.test.StandardTestDispatcher
import kotlinx.coroutines.test.resetMain
import kotlinx.coroutines.test.runTest
import kotlinx.coroutines.test.setMain
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Before
import org.junit.Test

/**
 * Unit test for the on-connect hook in [ConversationViewModel]: the injected
 * `onLinkOnline` lambda must fire exactly once per transition into
 * [LinkStatus.Online], never on a repeated Online emission (issue #363). This is what
 * gives the store-key deliverer its chance to unlock a Mac that came up locked.
 */
@OptIn(ExperimentalCoroutinesApi::class)
class ConversationViewModelUnlockOnConnectTest {
    private val dispatcher = StandardTestDispatcher()

    @Before fun setUp() = Dispatchers.setMain(dispatcher)

    @After fun tearDown() = Dispatchers.resetMain()

    private class FakeLinkStatusSource(private val flow: Flow<LinkStatus>) : LinkStatusSource {
        override fun status() = flow
    }

    private fun buildViewModel(
        linkStatusSource: LinkStatusSource,
        onLinkOnline: suspend () -> Unit,
    ) = ConversationViewModel(
        client = StubChatCompletionsClient,
        projectsClient = StubProjectsClient,
        linkStatusSource = linkStatusSource,
        sessionStore = InMemorySessionStateRepository(),
        onLinkOnline = onLinkOnline,
    )

    @Test
    fun onLinkOnlineFiresOncePerTransitionIntoOnline() =
        runTest(dispatcher) {
            val status = MutableStateFlow(LinkStatus.Connecting)
            var fired = 0

            buildViewModel(FakeLinkStatusSource(status)) { fired++ }

            dispatcher.scheduler.advanceUntilIdle()
            assertEquals("not online yet", 0, fired)

            status.value = LinkStatus.Online
            dispatcher.scheduler.advanceUntilIdle()
            assertEquals(1, fired)

            // Let the collector observe Offline before Online. A [MutableStateFlow]
            // conflates updates with no suspension point between them, so setting both
            // synchronously would collapse to a single Online and never look like a
            // reconnect; draining the scheduler in between makes the drop real.
            status.value = LinkStatus.Offline
            dispatcher.scheduler.advanceUntilIdle()
            status.value = LinkStatus.Online
            dispatcher.scheduler.advanceUntilIdle()
            assertEquals("re-fires on the next reconnect", 2, fired)
        }

    @Test
    fun onLinkOnlineDoesNotReFireOnASteadyOnlineReEmit() =
        runTest(dispatcher) {
            var fired = 0
            val source = FakeLinkStatusSource(flowOf(LinkStatus.Online, LinkStatus.Online))

            buildViewModel(source) { fired++ }
            dispatcher.scheduler.advanceUntilIdle()

            assertEquals("a repeated Online is not a new transition", 1, fired)
        }
}
