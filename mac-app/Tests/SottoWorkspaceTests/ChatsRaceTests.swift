// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import OrchestratorClient
@testable import SottoWorkspace
import Testing

/// The interleavings a human can actually produce: sending while a transcript loads,
/// switching chats mid-reply, refreshing the list during a turn. Each one is a way the
/// surface could end up showing a conversation that never happened.
@MainActor
@Suite("Chats model: overlapping work")
struct ChatsRaceTests {
    @Test("a turn cannot start while a transcript is still loading")
    func sendBlockedWhileLoading() async {
        let service = FakeChatsService()
        service.chats = [makeChat("a")]
        service.messages["a"] = [makeMessage("m1", chatID: "a", role: "user", content: "stored")]
        service.parksMessages = true
        let model = ChatsModel(service: service)
        let selecting = Task { await model.select("a") }
        await waitUntil("the transcript load to start") { model.phase == .loading }

        model.draft = "hi"
        #expect(model.canSend == false)
        model.send()

        #expect(service.streamed.isEmpty)
        service.releaseMessages()
        await selecting.value
        // The load's own assignment lands last, so a turn started here would have been
        // erased along with its reply.
        #expect(model.transcript.map(\.text) == ["stored"])
        #expect(model.draft == "hi")
    }

    @Test("switching chats mid-turn leaves the abandoned reply out of the new chat")
    func switchingChatsStrandsTheOldTurn() async {
        let service = FakeChatsService()
        service.chats = [makeChat("b")]
        service.messages["b"] = [makeMessage("m1", chatID: "b", role: "user", content: "chat b")]
        service.parksStream = true
        let model = ChatsModel(service: service)
        model.draft = "in the new chat"
        model.send()
        await waitUntil("the turn to start") { service.streamed.count == 1 }
        service.parked?.yield(.delta("partial"))
        await waitUntil("the first delta") { model.transcript.last?.text == "partial" }

        await model.select("b")
        // Everything the abandoned turn had buffered arrives after the switch.
        service.parked?.yield(.delta(" more"))
        service.parked?.yield(.routing(projectID: nil, chatID: "ghost"))
        service.parked?.finish()
        await settle()

        #expect(model.selection == "b")
        #expect(model.transcript.map(\.text) == ["chat b"])
        #expect(model.phase == .idle)
    }

    @Test("deltas buffered before Stop are not appended after it")
    func deltasAfterStopAreIgnored() async {
        let service = FakeChatsService()
        service.parksStream = true
        let model = ChatsModel(service: service)
        model.draft = "hi"
        model.send()
        await waitUntil("the turn to start") { service.streamed.count == 1 }
        service.parked?.yield(.delta("partial"))
        await waitUntil("the first delta") { model.transcript.last?.text == "partial" }

        model.cancelTurn()
        service.parked?.yield(.delta(" and more"))
        service.parked?.finish()
        await settle()

        #expect(model.transcript.map(\.text) == ["hi", "partial"])
        #expect(model.phase == .idle)
    }

    @Test("refreshing the list during a turn does not un-gate a second turn")
    func loadDuringATurnKeepsTheGate() async {
        let service = FakeChatsService()
        service.parksStream = true
        let model = ChatsModel(service: service)
        model.draft = "first"
        model.send()
        await waitUntil("the turn to start") { service.streamed.count == 1 }

        await model.load()

        #expect(model.phase == .streaming)
        model.draft = "second"
        #expect(model.canSend == false)
        model.send()
        #expect(service.streamed.count == 1)

        service.parked?.finish()
        await model.turnTask?.value
        #expect(model.phase == .idle)
    }

    @Test("a superseded transcript load never overwrites the chat that is open now")
    func supersededTranscriptLoadIsDropped() async {
        let service = FakeChatsService()
        service.chats = [makeChat("a"), makeChat("b")]
        service.messages["a"] = [makeMessage("m1", chatID: "a", role: "user", content: "from a")]
        service.messages["b"] = [makeMessage("m2", chatID: "b", role: "user", content: "from b")]
        service.parksMessages = true
        let model = ChatsModel(service: service)
        let first = Task { await model.select("a") }
        await waitUntil("the first load to start") { service.messageRequests == ["a"] }

        service.parksMessages = false
        await model.select("b")
        service.releaseMessages()
        await first.value
        await settle()

        #expect(model.selection == "b")
        #expect(model.transcript.map(\.text) == ["from b"])
    }

    @Test("reopening the section does not reopen a chat over the new one the user started")
    func reloadKeepsANewChatOpen() async {
        let service = FakeChatsService()
        service.chats = [makeChat("a", createdAt: 10)]
        let model = ChatsModel(service: service)
        await model.load()
        #expect(model.selection == "a")

        model.startNewChat()
        model.draft = "half a thought"
        // Switching sidebar sections and back rebuilds the pane, which runs `load`
        // again; the most recent chat must not silently take the new chat's place.
        await model.load()

        #expect(model.selection == nil)
        #expect(model.draft == "half a thought")
    }

    @Test("closing a chat while its transcript loads does not wedge the composer")
    func closingDuringALoadReleasesThePhase() async {
        let service = FakeChatsService()
        service.chats = [makeChat("a")]
        service.parksMessages = true
        let model = ChatsModel(service: service)
        let loading = Task { await model.select("a") }
        await waitUntil("the transcript load to start") { model.phase == .loading }

        // Closing the chat has no transcript to fetch, so nothing else will ever come
        // back to restore the phase the abandoned load left behind.
        await model.select(nil)

        #expect(model.phase == .idle)
        service.releaseMessages()
        await loading.value
        #expect(model.phase == .idle)
        model.draft = "hi"
        #expect(model.canSend)
    }

    @Test("a turn in a project chat carries its project id, or the server 404s the chat")
    func turnCarriesTheProjectID() async {
        let service = FakeChatsService()
        service.chats = [Chat(id: "a", projectID: "proj-1", title: nil, createdAt: 1)]
        service.events = [.delta("ok"), .finished(reason: "stop")]
        let model = ChatsModel(service: service)
        await model.load()
        model.draft = "hi"

        model.send()
        await model.turnTask?.value

        #expect(service.streamed.first?.chatID == "a")
        #expect(service.streamed.first?.projectID == "proj-1")
    }

    @Test("the project id the server echoes is adopted alongside the chat id")
    func adoptsTheEchoedProjectID() async {
        let service = FakeChatsService()
        service.events = [
            .routing(projectID: "proj-9", chatID: "srv-1"),
            .delta("ok"),
            .finished(reason: "stop"),
        ]
        let model = ChatsModel(service: service)
        model.draft = "hi"
        model.send()
        await model.turnTask?.value

        service.events = [.delta("again"), .finished(reason: "stop")]
        model.draft = "second"
        model.send()
        await model.turnTask?.value

        #expect(service.streamed.last?.chatID == "srv-1")
        #expect(service.streamed.last?.projectID == "proj-9")
    }

    @Test("starting a new chat forgets the previous chat's project scope")
    func newChatClearsTheProjectScope() async {
        let service = FakeChatsService()
        service.chats = [Chat(id: "a", projectID: "proj-1", title: nil, createdAt: 1)]
        service.events = [.delta("ok"), .finished(reason: "stop")]
        let model = ChatsModel(service: service)
        await model.load()

        model.startNewChat()
        model.draft = "hi"
        model.send()
        await model.turnTask?.value

        #expect(service.streamed.first?.chatID == nil)
        #expect(service.streamed.first?.projectID == nil)
    }
}
