// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import OrchestratorClient
@testable import SottoWorkspace
import Testing

@MainActor
@Suite("Projects model")
struct ProjectsModelTests {
    // MARK: - Loading

    @Test("load lists projects and the tool catalog, and opens the newest project")
    func loadOpensNewest() async {
        let service = FakeProjectsService()
        service.projects = [makeProject("b", name: "Work", createdAt: 20), makeProject("a", createdAt: 10)]
        service.tools = [makeTool("send_sms", displayName: "Send SMS", risk: .high)]
        service.chats["b"] = [makeChat("c1", title: "Launch")]
        let model = ProjectsModel(service: service)

        await model.load()

        #expect(model.projects.map(\.id) == ["b", "a"])
        #expect(model.tools.map(\.id) == ["send_sms"])
        #expect(model.selection == "b")
        #expect(model.chats.map(\.id) == ["c1"])
        #expect(model.phase == .idle)
        #expect(model.errorMessage == nil)
    }

    @Test("load on an empty store selects nothing and is not an error")
    func loadWithNoProjects() async {
        let model = ProjectsModel(service: FakeProjectsService())

        await model.load()

        #expect(model.projects.isEmpty)
        #expect(model.selection == nil)
        #expect(model.errorMessage == nil)
        #expect(model.phase == .idle)
    }

    @Test("a failed listing surfaces a message and does not wedge the phase")
    func loadFailure() async {
        let service = FakeProjectsService()
        service.projectsFailure = OrchestratorError.transport("connection refused")
        let model = ProjectsModel(service: service)

        await model.load()

        #expect(model.phase == .idle)
        #expect(model.errorMessage?.contains("connection refused") == true)
    }

    @Test("a failed tool catalog still leaves the project list usable")
    func toolCatalogFailureIsNotFatal() async {
        let service = FakeProjectsService()
        service.projects = [makeProject("a", name: "Work")]
        service.toolsFailure = FakeProjectsFailure.boom
        let model = ProjectsModel(service: service)

        await model.load()

        #expect(model.projects.map(\.id) == ["a"])
        #expect(model.tools.isEmpty)
        #expect(model.errorMessage != nil)
    }

    @Test("reloading keeps the open project rather than jumping back to the newest")
    func reloadKeepsSelection() async {
        let service = FakeProjectsService()
        service.projects = [makeProject("b", createdAt: 20), makeProject("a", createdAt: 10)]
        let model = ProjectsModel(service: service)
        await model.load()
        await model.select("a")

        await model.load()

        #expect(model.selection == "a")
    }

    @Test("a project deleted elsewhere closes rather than leaving a stale detail pane")
    func reloadClosesAVanishedProject() async {
        let service = FakeProjectsService()
        service.projects = [makeProject("a", name: "Work")]
        let model = ProjectsModel(service: service)
        await model.load()
        service.projects = []

        await model.load()

        #expect(model.selection == nil)
        #expect(model.chats.isEmpty)
    }

    // MARK: - Selection

    @Test("selecting a project loads its chats and seeds the instructions draft")
    func selectLoadsChatsAndDraft() async {
        let service = FakeProjectsService()
        service.projects = [
            makeProject("a", name: "Work", instructions: "Be terse.", createdAt: 20),
            makeProject("b", name: "Home", createdAt: 10),
        ]
        service.chats["b"] = [makeChat("c9", title: "Groceries")]
        let model = ProjectsModel(service: service)
        await model.load()

        await model.select("b")

        #expect(model.selection == "b")
        #expect(model.chats.map(\.id) == ["c9"])
        #expect(model.instructionsDraft.isEmpty)

        await model.select("a")

        #expect(model.instructionsDraft == "Be terse.")
    }

    @Test("closing the selection clears the detail state")
    func selectNilClearsDetail() async {
        let service = FakeProjectsService()
        service.projects = [makeProject("a", instructions: "Be terse.")]
        service.chats["a"] = [makeChat("c1")]
        let model = ProjectsModel(service: service)
        await model.load()

        await model.select(nil)

        #expect(model.selection == nil)
        #expect(model.chats.isEmpty)
        #expect(model.instructionsDraft.isEmpty)
        #expect(model.phase == .idle)
    }

    @Test("a late chat listing cannot overwrite a newer selection")
    func staleChatLoadIsDiscarded() async {
        let service = FakeProjectsService()
        service.projects = [makeProject("a", createdAt: 20), makeProject("b", createdAt: 10)]
        service.chats["a"] = [makeChat("from-a")]
        service.chats["b"] = [makeChat("from-b")]
        let model = ProjectsModel(service: service)
        await model.load()
        service.parksChats = true

        let slow = Task { await model.select("b") }
        await waitUntil("the parked listing to start") { service.chatRequests.last == "b" }
        service.parksChats = false
        await model.select("a")
        service.releaseChats()
        await slow.value

        #expect(model.selection == "a")
        #expect(model.chats.map(\.id) == ["from-a"])
    }

    // MARK: - Create, rename, delete

    @Test("creating a project opens it")
    func createOpensTheNewProject() async {
        let service = FakeProjectsService()
        let model = ProjectsModel(service: service)
        await model.load()

        await model.create(name: "  Planning  ")

        #expect(service.created == ["Planning"])
        #expect(model.projects.count == 1)
        #expect(model.selection == model.projects.first?.id)
    }

    @Test("a blank name never reaches the server")
    func createRejectsABlankName() async {
        let service = FakeProjectsService()
        let model = ProjectsModel(service: service)

        await model.create(name: "   ")

        #expect(service.created.isEmpty)
    }

    @Test("renaming sends only the name and updates the row in place")
    func renameSendsOnlyTheName() async {
        let service = FakeProjectsService()
        service.projects = [makeProject("a", name: "Work", instructions: "Be terse.")]
        let model = ProjectsModel(service: service)
        await model.load()

        await model.rename(id: "a", to: "  Work Stuff  ")

        #expect(service.edits.map(\.id) == ["a"])
        #expect(service.edits.first?.edit.name == "Work Stuff")
        #expect(service.edits.first?.edit.instructions == .unchanged)
        #expect(service.edits.first?.edit.toolOverrides == nil)
        #expect(model.projects.first?.name == "Work Stuff")
        #expect(model.projects.first?.instructions == "Be terse.")
    }

    @Test("renaming to blank is refused rather than sent as a 422")
    func renameRejectsABlankName() async {
        let service = FakeProjectsService()
        service.projects = [makeProject("a", name: "Work")]
        let model = ProjectsModel(service: service)
        await model.load()

        await model.rename(id: "a", to: "  ")

        #expect(service.edits.isEmpty)
        #expect(model.projects.first?.name == "Work")
    }

    @Test("deleting the open project closes it and drops the row")
    func deleteClosesTheOpenProject() async {
        let service = FakeProjectsService()
        service.projects = [makeProject("a", name: "Work", createdAt: 20), makeProject("b", createdAt: 10)]
        let model = ProjectsModel(service: service)
        await model.load()

        await model.delete(id: "a")

        #expect(service.deleted == ["a"])
        #expect(model.projects.map(\.id) == ["b"])
        #expect(model.selection == nil)
        #expect(model.chats.isEmpty)
    }

    @Test("deleting a project that is not open leaves the open one alone")
    func deleteOtherKeepsSelection() async {
        let service = FakeProjectsService()
        service.projects = [makeProject("a", createdAt: 20), makeProject("b", createdAt: 10)]
        let model = ProjectsModel(service: service)
        await model.load()

        await model.delete(id: "b")

        #expect(model.selection == "a")
        #expect(model.projects.map(\.id) == ["a"])
    }

    @Test("a failed delete keeps the row and reports why")
    func deleteFailureKeepsTheRow() async {
        let service = FakeProjectsService()
        service.projects = [makeProject("a", name: "Work")]
        service.deleteFailure = OrchestratorError.transport("connection refused")
        let model = ProjectsModel(service: service)
        await model.load()

        await model.delete(id: "a")

        #expect(model.projects.map(\.id) == ["a"])
        #expect(model.errorMessage?.contains("connection refused") == true)
    }
}
