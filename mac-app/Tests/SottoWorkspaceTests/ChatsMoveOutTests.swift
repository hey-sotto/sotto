// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import OrchestratorClient
@testable import SottoWorkspace
import Testing

/// The Chats pane's concurrent load and its "No project" move, which stays reachable
/// before the default project is known.
@MainActor
@Suite("Chats load and move out")
struct ChatsMoveOutTests {
    @Test("loading reads the chats and the projects together")
    func loadReadsChatsAndProjectsTogether() async {
        let service = organizedChatsService()
        service.chatsWaitsForProjects = true
        let model = ChatsModel(service: service)

        await model.load()

        #expect(service.projectsStartedBeforeChatsAnswered)
        #expect(model.defaultProject?.id == "default")
        #expect(model.errorMessage == nil)
    }

    @Test("No project stays offered when the default project is not known yet, and the move reads again")
    func moveOutRereadsProjects() async throws {
        let service = organizedChatsService()
        let projects = service.projects
        service.projects = projects.filter { !$0.isDefault }
        let model = ChatsModel(service: service)
        await model.load()
        let chat = try #require(model.chats.first { $0.id == "project-only" })
        #expect(model.defaultProject == nil)
        #expect(model.canMoveOut(chat))
        let reads = service.projectsCalls
        service.projects = projects

        await model.moveOutOfProject(chatID: "project-only")

        #expect(service.projectsCalls == reads + 1)
        #expect(service.updates == [ChatUpdate(id: "project-only", projectID: "default")])
        #expect(model.errorMessage == nil)
    }

    @Test("moving out when the brain still has no default shows an error and sends nothing")
    func moveOutWithNoDefaultAnywhere() async throws {
        let service = organizedChatsService()
        service.projects = service.projects.filter { !$0.isDefault }
        let model = ChatsModel(service: service)
        await model.load()
        let chat = try #require(model.chats.first { $0.id == "project-only" })
        #expect(model.canMoveOut(chat))

        await model.moveOutOfProject(chatID: "project-only")

        #expect(service.updates.isEmpty)
        #expect(model.errorMessage?.contains("no default project") == true)
    }

    @Test("moving out when the projects cannot be read shows that failure and sends nothing")
    func moveOutWhenProjectsUnreadable() async {
        let service = organizedChatsService()
        service.projects = service.projects.filter { !$0.isDefault }
        let model = ChatsModel(service: service)
        await model.load()
        service.projectsFailure = FakeChatsFailure.boom

        await model.moveOutOfProject(chatID: "project-only")

        #expect(service.updates.isEmpty)
        #expect(model.errorMessage == ChatsModel.describe(FakeChatsFailure.boom))
    }
}
