// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import OrchestratorClient
@testable import SottoWorkspace
import Testing

@MainActor
@Suite("Chats model: one streamed turn")
struct ChatsTurnTests {
    @Test("send streams the reply into the transcript and clears the draft")
    func sendStreamsReply() async {
        let service = FakeChatsService()
        service.events = [
            .routing(projectID: "p1", chatID: "new-chat"),
            .role("assistant"),
            .delta("Three "),
            .delta("open items."),
            .finished(reason: "stop"),
        ]
        service.chats = [makeChat("new-chat", title: "Launch")]
        let model = ChatsModel(service: service)
        model.draft = "  what is left?  "

        model.send()
        await model.turnTask?.value

        #expect(model.draft.isEmpty)
        #expect(model.transcript.map(\.text) == ["what is left?", "Three open items."])
        #expect(model.transcript.map(\.author) == [.user, .assistant])
        #expect(model.transcript.allSatisfy { !$0.isStreaming })
        #expect(model.phase == .idle)
    }

    @Test("each reply reports the model that served it, and the transcript ignores it")
    func aReplyReportsItsServedModel() async {
        let service = FakeChatsService()
        service.events = [
            .routing(projectID: nil, chatID: "c1"),
            .served(model: "gemma4:31b-mlx"),
            .role("assistant"),
            .delta("Hi."),
            .finished(reason: "stop"),
        ]
        let sink = RecordingServedModelSink()
        let model = ChatsModel(service: service, servedModels: sink)
        model.draft = "hello"

        model.send()
        await model.turnTask?.value

        #expect(sink.reports == ["gemma4:31b-mlx"])
        #expect(model.transcript.map(\.text) == ["hello", "Hi."])
    }

    @Test("send adopts the chat id the server echoed, so the next turn is not an orphan")
    func sendAdoptsEchoedChatID() async {
        let service = FakeChatsService()
        service.events = [.routing(projectID: nil, chatID: "srv-1"), .delta("ok"), .finished(reason: "stop")]
        let model = ChatsModel(service: service)
        model.draft = "hello"

        model.send()
        await model.turnTask?.value

        #expect(model.selection == "srv-1")
        #expect(service.streamed.first?.chatID == nil)

        service.events = [.delta("again"), .finished(reason: "stop")]
        model.draft = "second"
        model.send()
        await model.turnTask?.value

        #expect(service.streamed.count == 2)
        #expect(service.streamed.last?.chatID == "srv-1")
    }

    @Test("the request carries the prior user and assistant turns as history")
    func sendCarriesHistory() async {
        let service = FakeChatsService()
        service.chats = [makeChat("a")]
        service.messages["a"] = [
            makeMessage("m0", chatID: "a", role: "system", content: "ignored"),
            makeMessage("m1", chatID: "a", role: "user", content: "one"),
            makeMessage("m2", chatID: "a", role: "assistant", content: "two"),
            makeMessage("m3", chatID: "a", role: "tool", content: "ignored too"),
        ]
        service.events = [.delta("four"), .finished(reason: "stop")]
        let model = ChatsModel(service: service)
        await model.load()
        model.draft = "three"

        model.send()
        await model.turnTask?.value

        #expect(service.streamed.first?.messages == [
            .user("one"),
            .assistant("two"),
            .user("three"),
        ])
        #expect(service.streamed.first?.model == "sotto")
    }

    @Test("an empty draft sends nothing")
    func sendIgnoresEmptyDraft() async {
        let service = FakeChatsService()
        let model = ChatsModel(service: service)
        model.draft = "   \n "

        model.send()
        await model.turnTask?.value

        #expect(service.streamed.isEmpty)
        #expect(model.transcript.isEmpty)
    }

    @Test("a failed turn reports the error and drops the empty reply bubble")
    func sendFailureReported() async {
        let service = FakeChatsService()
        service.streamFailure = OrchestratorError.api(
            status: 404,
            message: "unknown model",
            type: "invalid_request_error",
            param: "model",
            code: "model_not_found"
        )
        let model = ChatsModel(service: service)
        model.draft = "hi"

        model.send()
        await model.turnTask?.value

        #expect(model.transcript.map(\.author) == [.user])
        #expect(model.errorMessage?.contains("unknown model") == true)
        #expect(model.phase == .idle)
    }

    @Test("a turn that failed mid-reply keeps what arrived")
    func sendFailureKeepsPartialReply() async {
        let service = FakeChatsService()
        service.events = [.delta("half a th")]
        service.streamFailure = OrchestratorError.truncatedStream
        let model = ChatsModel(service: service)
        model.draft = "hi"

        model.send()
        await model.turnTask?.value

        #expect(model.transcript.map(\.text) == ["hi", "half a th"])
        #expect(model.transcript.allSatisfy { !$0.isStreaming })
        #expect(model.errorMessage != nil)
    }

    @Test("send is ignored while a turn is already streaming")
    func sendIgnoredWhileStreaming() async {
        let service = FakeChatsService()
        service.parksStream = true
        let model = ChatsModel(service: service)
        model.draft = "first"
        model.send()
        await waitUntil("the turn to start") { service.streamed.count == 1 }

        model.draft = "second"
        model.send()

        #expect(service.streamed.count == 1)
        #expect(model.draft == "second")
        service.parked?.finish()
        await model.turnTask?.value
    }

    @Test("stopping a turn keeps the partial reply and returns to idle")
    func cancelTurnKeepsPartialReply() async {
        let service = FakeChatsService()
        service.parksStream = true
        let model = ChatsModel(service: service)
        model.draft = "hi"
        model.send()
        await waitUntil("the turn to start") { service.streamed.count == 1 }
        service.parked?.yield(.delta("partial"))
        await waitUntil("the first delta") { model.transcript.last?.text == "partial" }

        model.cancelTurn()
        await model.turnTask?.value

        #expect(model.phase == .idle)
        #expect(model.transcript.map(\.text) == ["hi", "partial"])
        #expect(model.transcript.allSatisfy { !$0.isStreaming })
        #expect(model.errorMessage == nil)
    }

    @Test("a finished turn refreshes the chat list so a new chat and its title appear")
    func sendRefreshesChatList() async {
        let service = FakeChatsService()
        service.events = [.routing(projectID: nil, chatID: "srv-1"), .delta("ok"), .finished(reason: "stop")]
        let model = ChatsModel(service: service)
        await model.load()
        service.chats = [makeChat("srv-1", title: "Launch checklist")]
        model.draft = "hi"

        model.send()
        await model.turnTask?.value

        #expect(model.chats.map(\.title) == ["Launch checklist"])
    }
}
