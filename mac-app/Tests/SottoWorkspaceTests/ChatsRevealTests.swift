// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import OrchestratorClient
@testable import SottoWorkspace
import Testing

/// A chat another section asks to open (`requestReveal`), and the banner a Chats load or
/// action leaves behind.
@MainActor
@Suite("Chats reveal and errors")
struct ChatsRevealTests {
    @Test("a chat asked for while a turn streams opens, as a click on it would")
    func revealDuringATurnOpensTheChat() async {
        let service = organizedChatsService()
        service.parksStream = true
        let model = ChatsModel(service: service)
        await model.load()
        model.draft = "hello"
        model.send()
        await waitUntil("the turn to start") { service.streamed.count == 1 }

        model.requestReveal(chatID: "project-only")
        await model.load()

        #expect(model.selection == "project-only")
        #expect(model.selectedProjectID == "work")
        #expect(model.phase == .idle)
        service.parked?.finish()
    }

    @Test("a chat asked for is never opened later by an unrelated load")
    func revealIsNotLeftForALaterLoad() async {
        let service = organizedChatsService()
        service.chatsFailure = OrchestratorError.transport("connection refused")
        let model = ChatsModel(service: service)

        model.requestReveal(chatID: "project-only")
        await model.load()
        service.chatsFailure = nil
        await model.select("recent-default")
        await model.load()

        #expect(model.selection == "recent-default")
        #expect(!service.messageRequests.contains("project-only"))
    }

    @Test("asking for the chat whose reply is streaming leaves the reply running")
    func revealOfTheOpenChatKeepsItsTurn() async {
        let service = organizedChatsService()
        service.parksStream = true
        let model = ChatsModel(service: service)
        await model.load()
        let open = model.selection
        model.draft = "hello"
        model.send()
        await waitUntil("the turn to start") { service.streamed.count == 1 }

        model.requestReveal(chatID: open ?? "")
        await model.load()

        #expect(model.phase == .streaming)
        service.parked?.finish()
        await model.turnTask?.value
    }

    @Test("a failed projects read stays on screen after the load opens a chat")
    func projectsFailureSurvivesTheAutoOpen() async {
        let service = organizedChatsService()
        service.projectsFailure = OrchestratorError.transport("connection refused")
        let model = ChatsModel(service: service)

        await model.load()

        #expect(model.selection != nil)
        #expect(model.errorMessage?.contains("connection refused") == true)
    }

    @Test("an action that works clears the banner an earlier failure left")
    func successfulUpdateClearsTheError() async {
        let service = organizedChatsService()
        service.updateFailure = OrchestratorError.transport("connection refused")
        let model = ChatsModel(service: service)
        await model.load()
        await model.keep(chatID: "voice-new")
        #expect(model.errorMessage != nil)

        service.updateFailure = nil
        await model.keep(chatID: "voice-new")

        #expect(model.errorMessage == nil)
    }
}
