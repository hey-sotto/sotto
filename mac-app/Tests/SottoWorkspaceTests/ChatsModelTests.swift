// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import OrchestratorClient
@testable import SottoWorkspace
import Testing

@MainActor
@Suite("Chats model")
struct ChatsModelTests {
    // MARK: - Loading

    @Test("load lists chats and opens the most recent one")
    func loadOpensMostRecent() async {
        let service = FakeChatsService()
        service.chats = [makeChat("b", title: "Launch", createdAt: 20), makeChat("a", createdAt: 10)]
        service.messages["b"] = [
            makeMessage("m1", chatID: "b", role: "user", content: "hi"),
            makeMessage("m2", chatID: "b", role: "assistant", content: "hello"),
        ]
        let model = ChatsModel(service: service)

        await model.load()

        #expect(model.chats.map(\.id) == ["b", "a"])
        #expect(model.selection == "b")
        #expect(model.transcript.map(\.text) == ["hi", "hello"])
        #expect(model.transcript.map(\.author) == [.user, .assistant])
        #expect(model.phase == .idle)
        #expect(model.errorMessage == nil)
    }

    @Test("load on an empty store leaves a new, unsaved chat open")
    func loadWithNoChats() async {
        let model = ChatsModel(service: FakeChatsService())

        await model.load()

        #expect(model.chats.isEmpty)
        #expect(model.selection == nil)
        #expect(model.transcript.isEmpty)
        #expect(model.errorMessage == nil)
    }

    @Test("a failed listing surfaces a message and does not wedge the phase")
    func loadFailure() async {
        let service = FakeChatsService()
        service.chatsFailure = OrchestratorError.transport("connection refused")
        let model = ChatsModel(service: service)

        await model.load()

        #expect(model.phase == .idle)
        #expect(model.errorMessage?.contains("connection refused") == true)
    }

    @Test("selecting a chat loads its transcript")
    func selectLoadsTranscript() async {
        let service = FakeChatsService()
        service.chats = [makeChat("a", createdAt: 20), makeChat("b", createdAt: 10)]
        service.messages["a"] = [makeMessage("m1", chatID: "a", role: "user", content: "first")]
        service.messages["b"] = [makeMessage("m2", chatID: "b", role: "user", content: "second")]
        let model = ChatsModel(service: service)
        await model.load()

        await model.select("b")

        #expect(model.selection == "b")
        #expect(model.transcript.map(\.text) == ["second"])
    }

    @Test("a stored tool or system message is kept in the transcript, tagged by author")
    func transcriptKeepsEveryRole() async {
        let service = FakeChatsService()
        service.chats = [makeChat("a")]
        service.messages["a"] = [
            makeMessage("m1", chatID: "a", role: "system", content: "you are sotto"),
            makeMessage("m2", chatID: "a", role: "user", content: "timer"),
            makeMessage("m3", chatID: "a", role: "tool", content: "set_timer ok"),
            makeMessage("m4", chatID: "a", role: "assistant", content: "done"),
        ]
        let model = ChatsModel(service: service)

        await model.load()

        #expect(model.transcript.map(\.author) == [.system, .user, .tool, .assistant])
    }

    @Test("starting a new chat clears the selection and the transcript")
    func startNewChat() async {
        let service = FakeChatsService()
        service.chats = [makeChat("a")]
        service.messages["a"] = [makeMessage("m1", chatID: "a", role: "user", content: "hi")]
        let model = ChatsModel(service: service)
        await model.load()

        model.startNewChat()

        #expect(model.selection == nil)
        #expect(model.transcript.isEmpty)
        #expect(model.draft.isEmpty)
    }

    // MARK: - Managing chats

    @Test("deleting the open chat removes the row and clears the transcript")
    func deleteOpenChat() async {
        let service = FakeChatsService()
        service.chats = [makeChat("a"), makeChat("b")]
        service.messages["a"] = [makeMessage("m1", chatID: "a", role: "user", content: "hi")]
        let model = ChatsModel(service: service)
        await model.load()

        await model.delete(chatID: "a")

        #expect(service.deleted == ["a"])
        #expect(model.chats.map(\.id) == ["b"])
        #expect(model.selection == nil)
        #expect(model.transcript.isEmpty)
    }

    @Test("a failed delete keeps the chat and reports why")
    func deleteFailure() async {
        let service = FakeChatsService()
        service.chats = [makeChat("a")]
        service.deleteFailure = FakeChatsFailure.boom
        let model = ChatsModel(service: service)
        await model.load()

        await model.delete(chatID: "a")

        #expect(model.chats.map(\.id) == ["a"])
        #expect(model.errorMessage != nil)
    }

    @Test("renaming a chat updates its row in place")
    func renameChat() async {
        let service = FakeChatsService()
        service.chats = [makeChat("a", title: "Old"), makeChat("b")]
        let model = ChatsModel(service: service)
        await model.load()

        await model.rename(chatID: "a", title: "New title")

        #expect(service.renames.map(\.title) == ["New title"])
        #expect(model.chats.first?.title == "New title")
        #expect(model.chats.map(\.id) == ["a", "b"])
    }

    @Test("a blank rename clears the title rather than storing whitespace")
    func renameToBlankClearsTitle() async {
        let service = FakeChatsService()
        service.chats = [makeChat("a", title: "Old")]
        let model = ChatsModel(service: service)
        await model.load()

        await model.rename(chatID: "a", title: "   ")

        #expect(service.renames.map(\.title) == [String?.none])
        #expect(model.chats.first?.title == nil)
    }
}
