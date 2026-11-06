// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import OrchestratorClient
@testable import SottoWorkspace
import Testing

/// A store with the default project, one real project, and one chat of every kind.
@MainActor func organizedChatsService() -> FakeChatsService {
    let service = FakeChatsService()
    service.projects = [
        makeProject("work", name: "Work", createdAt: 2),
        makeProject("default", name: "default", createdAt: 1, isDefault: true),
    ]
    service.chats = [
        makeChat("voice-new", hidden: true, lastActivityAt: 90),
        makeChat("pinned-project", projectID: "work", pinned: true, lastActivityAt: 80),
        makeChat("recent-default", projectID: "default", lastActivityAt: 70),
        makeChat("project-only", projectID: "work", lastActivityAt: 60),
        makeChat("voice-old", projectID: "default", hidden: true, lastActivityAt: 50),
        makeChat("pinned-default", projectID: "default", pinned: true, lastActivityAt: 40),
        makeChat("recent-legacy", lastActivityAt: 75),
    ]
    return service
}

/// How the Chats pane organizes one `hidden=any` read: Pinned, then Recents, then the
/// collapsed Voice commands, each newest activity first, plus the actions on a row
/// (Keep, Pin, Share, Move) and the warm on selection.
@MainActor
@Suite("Chats organization")
struct ChatsOrganizationTests {
    @Test("load never opens a hidden voice chat, however recent it is")
    func hiddenChatNotAutoOpened() async {
        let service = organizedChatsService()
        let model = ChatsModel(service: service)

        await model.load()

        #expect(model.selection == "pinned-project")
        #expect(service.updates.isEmpty)
    }

    @Test("load with only hidden chats leaves a new chat open")
    func onlyHiddenChatsOpenNothing() async {
        let service = FakeChatsService()
        service.chats = [makeChat("voice", hidden: true, lastActivityAt: 10)]
        let model = ChatsModel(service: service)

        await model.load()

        #expect(model.selection == nil)
        #expect(service.messageRequests.isEmpty)
    }

    @Test("the voice section counts every hidden chat and lists them newest first")
    func voiceSectionCountsHidden() async {
        let model = ChatsModel(service: organizedChatsService())

        await model.load()

        #expect(model.voiceCommandsCount == 2)
        #expect(model.voiceChats.map(\.id) == ["voice-new", "voice-old"])
        #expect(ChatsModel.voiceCommandsTitle(count: model.voiceCommandsCount) == "Voice commands (2)")
    }

    @Test("pinned holds every pinned chat, project chats included, and recents only the rest outside projects")
    func pinnedAndRecents() async {
        let model = ChatsModel(service: organizedChatsService())

        await model.load()

        #expect(model.pinnedChats.map(\.id) == ["pinned-project", "pinned-default"])
        #expect(model.recentChats.map(\.id) == ["recent-legacy", "recent-default"])
    }

    @Test("opening a hidden chat to read it never promotes it")
    func openingHiddenChatDoesNotPromote() async {
        let service = organizedChatsService()
        let model = ChatsModel(service: service)
        await model.load()

        await model.select("voice-new")

        #expect(model.selection == "voice-new")
        #expect(service.updates.isEmpty)
        #expect(model.voiceChats.map(\.id).contains("voice-new"))
    }

    @Test("keep sends hidden false and moves the chat into recents")
    func keepPromotes() async {
        let service = organizedChatsService()
        let model = ChatsModel(service: service)
        await model.load()

        await model.keep(chatID: "voice-new")

        #expect(service.updates == [ChatUpdate(id: "voice-new", hidden: false)])
        #expect(model.voiceChats.map(\.id) == ["voice-old"])
        #expect(model.recentChats.first?.id == "voice-new")
        #expect(model.errorMessage == nil)
    }

    @Test("pinning a voice chat keeps it too, in one write")
    func pinVoiceChatKeepsIt() async {
        let service = organizedChatsService()
        let model = ChatsModel(service: service)
        await model.load()

        await model.keepAndPin(chatID: "voice-old")

        #expect(service.updates == [ChatUpdate(id: "voice-old", pinned: true, hidden: false)])
        #expect(model.pinnedChats.map(\.id) == ["pinned-project", "voice-old", "pinned-default"])
        #expect(model.voiceChats.map(\.id) == ["voice-new"])
    }

    @Test("pin toggles the pin")
    func pinToggles() async {
        let service = organizedChatsService()
        let model = ChatsModel(service: service)
        await model.load()

        await model.setPinned(chatID: "recent-default", true)
        await model.setPinned(chatID: "pinned-project", false)

        #expect(service.updates == [
            ChatUpdate(id: "recent-default", pinned: true),
            ChatUpdate(id: "pinned-project", pinned: false),
        ])
        #expect(model.pinnedChats.map(\.id) == ["recent-default", "pinned-default"])
    }

    @Test("sharing is offered only for a chat in a real project")
    func shareOnlyInProject() async throws {
        let service = organizedChatsService()
        let model = ChatsModel(service: service)
        await model.load()

        let projectChat = try #require(model.chats.first { $0.id == "pinned-project" })
        let defaultChat = try #require(model.chats.first { $0.id == "recent-default" })
        #expect(model.canShare(projectChat))
        #expect(!model.canShare(defaultChat))

        await model.setShared(chatID: "pinned-project", true)

        #expect(service.updates == [ChatUpdate(id: "pinned-project", shared: true)])
        #expect(model.chats.first { $0.id == "pinned-project" }?.shared == true)
    }

    @Test("moving out of a project names the default project, never null")
    func moveOutNamesDefault() async {
        let service = organizedChatsService()
        let model = ChatsModel(service: service)
        await model.load()

        await model.moveOutOfProject(chatID: "project-only")

        #expect(service.updates == [ChatUpdate(id: "project-only", projectID: "default")])
        #expect(model.recentChats.map(\.id).contains("project-only"))
    }

    @Test("the move targets are the real projects other than the chat's own")
    func moveTargets() async throws {
        let service = organizedChatsService()
        service.projects.append(makeProject("home", name: "Home", createdAt: 3))
        let model = ChatsModel(service: service)
        await model.load()

        let chat = try #require(model.chats.first { $0.id == "project-only" })
        #expect(model.moveTargets(for: chat).map(\.id) == ["home"])
        #expect(model.canMoveOut(chat))
        let recent = try #require(model.chats.first { $0.id == "recent-default" })
        #expect(model.moveTargets(for: recent).map(\.id) == ["work", "home"])
        #expect(!model.canMoveOut(recent))

        await model.move(chatID: "recent-default", toProject: "home")

        #expect(service.updates == [ChatUpdate(id: "recent-default", projectID: "home")])
    }

    @Test("moving the open chat carries its new project into the next turn")
    func moveOpenChatRebinds() async {
        let service = organizedChatsService()
        let model = ChatsModel(service: service)
        await model.load()
        await model.select("recent-default")

        await model.move(chatID: "recent-default", toProject: "work")

        #expect(model.selectedProjectID == "work")
    }

    @Test("selecting a chat warms it, and a failed warm is not an error")
    func selectWarms() async {
        let service = organizedChatsService()
        service.warmFailure = FakeChatsFailure.boom
        let model = ChatsModel(service: service)

        await model.load()
        await model.select("recent-default")
        await waitUntil("both warms") { service.warmed.count == 2 }

        #expect(service.warmed == ["pinned-project", "recent-default"])
        #expect(model.errorMessage == nil)
    }

    @Test("a failed update reports and changes nothing")
    func failedUpdateReports() async {
        let service = organizedChatsService()
        service.updateFailure = OrchestratorError.transport("connection refused")
        let model = ChatsModel(service: service)
        await model.load()

        await model.keep(chatID: "voice-new")

        #expect(model.voiceCommandsCount == 2)
        #expect(model.errorMessage?.contains("connection refused") == true)
    }

    // MARK: - Fix round 1

    @Test("a project chat opened from another section is selected with its project bound")
    func revealOpensChatFromAnotherSection() async {
        let service = organizedChatsService()
        let model = ChatsModel(service: service)

        model.requestReveal(chatID: "project-only")
        await model.load()

        #expect(model.selection == "project-only")
        #expect(model.selectedProjectID == "work")
        #expect(service.messageRequests == ["project-only"])

        await model.load()

        #expect(model.selection == "project-only")
    }

    @Test("a reveal is the pane's load target: one transcript read and one warm")
    func revealIsTheLoadTarget() async {
        let service = organizedChatsService()
        let model = ChatsModel(service: service)

        // What the workspace does: ask, then the Chats pane opens and loads.
        model.requestReveal(chatID: "project-only")
        await model.load()
        await settle()

        #expect(model.selection == "project-only")
        #expect(model.selectedProjectID == "work")
        #expect(service.messageRequests == ["project-only"])
        #expect(service.warmed == ["project-only"])

        await model.load()
        await settle()

        #expect(service.messageRequests == ["project-only"])
        #expect(service.warmed == ["project-only"])
    }

    @Test("a store with only unpinned project chats shows the empty state")
    func emptyStateKeysOnSections() async {
        let service = organizedChatsService()
        service.chats = [makeChat("project-only", projectID: "work", lastActivityAt: 60)]
        let model = ChatsModel(service: service)

        await model.load()

        #expect(!model.chats.isEmpty)
        #expect(!model.hasListedChats)
    }

    @Test("a failed projects read keeps the last good list")
    func failedProjectsReadKeepsList() async {
        let service = organizedChatsService()
        let model = ChatsModel(service: service)
        await model.load()

        service.projectsFailure = OrchestratorError.transport("connection refused")
        await model.load()

        #expect(model.projects.map(\.id) == ["work", "default"])
        #expect(!model.recentChats.map(\.id).contains("project-only"))
    }

    @Test("with no projects ever read, a chat whose project is unknown shows in Recents")
    func unknownProjectChatsShowInRecents() async {
        let service = organizedChatsService()
        service.projectsFailure = OrchestratorError.transport("connection refused")
        let model = ChatsModel(service: service)

        await model.load()

        #expect(model.recentChats.map(\.id).contains("project-only"))
    }

    @Test("a finished turn re-reads the chats but not the projects, and shows no projects error")
    func turnDoesNotRereadProjects() async {
        let service = organizedChatsService()
        let model = ChatsModel(service: service)
        await model.load()
        let projectReads = service.projectsCalls
        let chatReads = service.chatsCalls
        service.projectsFailure = OrchestratorError.transport("connection refused")
        service.events = [
            .routing(projectID: "default", chatID: "recent-default"),
            .delta("Hi."),
            .finished(reason: "stop"),
        ]
        model.draft = "hello"

        model.send()
        await model.turnTask?.value

        #expect(service.chatsCalls == chatReads + 1)
        #expect(service.projectsCalls == projectReads)
        #expect(model.errorMessage == nil)
    }

    @Test("moving out with no default known reads the projects again, quietly")
    func moveOutRereadsProjects() async {
        let service = organizedChatsService()
        let projects = service.projects
        service.projects = projects.filter { !$0.isDefault }
        let model = ChatsModel(service: service)
        await model.load()
        service.projects = projects

        await model.moveOutOfProject(chatID: "project-only")

        #expect(service.updates == [ChatUpdate(id: "project-only", projectID: "default")])
    }
}
