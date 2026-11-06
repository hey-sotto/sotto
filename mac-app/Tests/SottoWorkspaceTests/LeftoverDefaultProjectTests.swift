// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import OrchestratorClient
@testable import SottoWorkspace
import Testing

/// A leftover copy of the default project (named exactly `default`, no instructions, not
/// flagged `is_default`) left by an older brain: never shown as a project anywhere, and
/// its chats count as "No project". A move out still names the real default.
@MainActor
@Suite("Leftover default projects")
struct LeftoverDefaultProjectTests {
    /// The organized store plus a leftover copy of the default project holding one chat,
    /// and a project the owner named `default` and gave instructions.
    private func serviceWithLeftover() -> FakeChatsService {
        let service = organizedChatsService()
        service.projects += [
            makeProject("leftover", name: "default", createdAt: 3),
            makeProject("named", name: "default", instructions: "Be brief.", createdAt: 4),
        ]
        service.chats += [
            makeChat("in-leftover", projectID: "leftover", lastActivityAt: 65),
            makeChat("in-named", projectID: "named", lastActivityAt: 64),
        ]
        return service
    }

    @Test("only an unflagged, uninstructed project named exactly default is a leftover")
    func leftoverPredicate() {
        #expect(makeProject("a", name: "default").isLeftoverDefault)
        #expect(makeProject("b", name: " default\n", instructions: " ").isLeftoverDefault)
        #expect(!makeProject("c", name: "default", isDefault: true).isLeftoverDefault)
        #expect(!makeProject("d", name: "default", instructions: "Be brief.").isLeftoverDefault)
        #expect(!makeProject("e", name: "Default").isLeftoverDefault)
        #expect(!makeProject("f", name: "default", isDefault: true).isShownAsProject)
        #expect(!makeProject("g", name: "default").isShownAsProject)
        #expect(makeProject("h", name: "Work").isShownAsProject)
    }

    @Test("a chat in a leftover copy of the default project counts as no project")
    func leftoverChatsShowInRecents() async throws {
        let model = ChatsModel(service: serviceWithLeftover())

        await model.load()

        #expect(model.recentChats.map(\.id).contains("in-leftover"))
        #expect(!model.recentChats.map(\.id).contains("in-named"))
        let chat = try #require(model.chats.first { $0.id == "in-leftover" })
        #expect(!model.isInProject(chat))
        #expect(model.projectName(for: chat) == nil)
        #expect(!model.canShare(chat))
        #expect(!model.canMoveOut(chat))
    }

    @Test("a leftover copy is never a move target, and a move out names the real default")
    func leftoverIsNeverAMoveTarget() async throws {
        let service = serviceWithLeftover()
        let model = ChatsModel(service: service)
        await model.load()

        let chat = try #require(model.chats.first { $0.id == "project-only" })
        #expect(model.moveTargets(for: chat).map(\.id) == ["named"])
        #expect(model.defaultProject?.id == "default")

        await model.moveOutOfProject(chatID: "project-only")

        #expect(service.updates == [ChatUpdate(id: "project-only", projectID: "default")])
    }

    @Test("with no default project, a leftover copy is still not used for a move out")
    func leftoverNeverStandsInForTheDefault() async {
        let service = serviceWithLeftover()
        service.projects.removeAll(where: \.isDefault)
        let model = ChatsModel(service: service)
        await model.load()

        await model.moveOutOfProject(chatID: "project-only")

        #expect(service.updates.isEmpty)
        #expect(model.errorMessage != nil)
    }

    @Test("a leftover copy of the default project never shows as a project")
    func leftoverDefaultExcluded() async {
        let service = FakeProjectsService()
        service.projects = [
            makeProject("leftover", name: "default", createdAt: 40),
            makeProject("padded", name: "  default ", instructions: "  ", createdAt: 35),
            makeProject("default", name: "default", createdAt: 30, isDefault: true),
            makeProject("named", name: "default", instructions: "Be brief.", createdAt: 25),
            makeProject("capital", name: "Default", createdAt: 22),
            makeProject("work", name: "Work", createdAt: 20),
        ]
        let model = ProjectsModel(service: service)

        await model.load()

        #expect(model.projects.map(\.id) == ["named", "capital", "work"])
        #expect(model.selection == "named")
    }

    @Test("a project cannot be created or renamed to the default project's name")
    func reservedNameRefused() async {
        let service = FakeProjectsService()
        service.projects = [makeProject("work", name: "Work")]
        let model = ProjectsModel(service: service)
        await model.load()

        await model.create(name: " default ")

        #expect(service.created.isEmpty)
        #expect(model.errorMessage?.contains("reserved") == true)

        await model.rename(id: "work", to: "default")

        #expect(service.edits.isEmpty)
        #expect(model.projects.map(\.name) == ["Work"])

        await model.create(name: "Default")

        #expect(service.created == ["Default"])
    }

    @Test("a leftover copy of the default project is no project in the Memory pane too")
    func scopePickerExcludesLeftoverDefault() async {
        let service = FakeMemoriesService()
        service.stored = [makeMemory("a", scope: .project, projectID: "leftover")]
        service.projects = [
            makeProject("p1", name: "Work"),
            makeProject("leftover", name: "default"),
            makeProject("default", name: "default", isDefault: true),
        ]
        let model = MemoriesModel(service: service)

        await model.load()

        #expect(model.scopeProjects.map(\.id) == ["p1"])
        #expect(model.selectedNoProjectScope == "leftover")
        #expect(model.projectName(for: "leftover") == "No project")
        #expect(model.projectName(for: "p1") == "Work")
    }
}
