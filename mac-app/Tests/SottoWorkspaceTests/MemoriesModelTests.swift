// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import OrchestratorClient
@testable import SottoWorkspace
import Testing

@MainActor
@Suite("Memories model")
struct MemoriesModelTests {
    // MARK: - Loading

    @Test("load lists memories newest-edited first, with the projects that scope them")
    func loadListsAndOpensNewest() async {
        let service = FakeMemoriesService()
        service.stored = [
            makeMemory("a", content: "Older", updatedAt: 10),
            makeMemory("b", content: "Newer", updatedAt: 20),
        ]
        service.projects = [makeProject("p1", name: "Work")]
        let model = MemoriesModel(service: service)

        await model.load()

        #expect(model.memories.map(\.id) == ["b", "a"])
        #expect(model.projects.map(\.id) == ["p1"])
        #expect(model.selection == "b")
        #expect(model.contentDraft == "Newer")
        #expect(model.phase == .idle)
        #expect(model.errorMessage == nil)
    }

    @Test("an empty store selects nothing and is not an error")
    func loadWithNoMemories() async {
        let model = MemoriesModel(service: FakeMemoriesService())

        await model.load()

        #expect(model.memories.isEmpty)
        #expect(model.selection == nil)
        #expect(model.errorMessage == nil)
        #expect(model.phase == .idle)
    }

    @Test("a failed listing surfaces a message and does not wedge the phase")
    func loadFailure() async {
        let service = FakeMemoriesService()
        service.memoriesFailure = OrchestratorError.transport("connection refused")
        let model = MemoriesModel(service: service)

        await model.load()

        #expect(model.phase == .idle)
        #expect(model.errorMessage?.contains("connection refused") == true)
    }

    @Test("a failed project listing still leaves the memories readable")
    func projectListingFailureIsNotFatal() async {
        let service = FakeMemoriesService()
        service.stored = [makeMemory("a")]
        service.projectsFailure = FakeMemoriesFailure.boom
        let model = MemoriesModel(service: service)

        await model.load()

        #expect(model.memories.map(\.id) == ["a"])
        #expect(model.errorMessage != nil)
    }

    @Test("reloading keeps the open memory rather than jumping back to the newest")
    func reloadKeepsSelection() async {
        let service = FakeMemoriesService()
        service.stored = [makeMemory("a", updatedAt: 10), makeMemory("b", updatedAt: 20)]
        let model = MemoriesModel(service: service)
        await model.load()
        await model.select("a")

        await model.load()

        #expect(model.selection == "a")
    }

    @Test("a memory forgotten elsewhere closes rather than leaving a dangling selection")
    func reloadClosesAVanishedMemory() async {
        let service = FakeMemoriesService()
        service.stored = [makeMemory("a", updatedAt: 10)]
        let model = MemoriesModel(service: service)
        await model.load()
        service.stored = []

        await model.load()

        #expect(model.selection == nil)
        #expect(model.contentDraft.isEmpty)
    }

    // MARK: - Filtering

    @Test("the scope filter narrows the listing at the endpoint, not in the pane")
    func filterIsPushedToTheService() async {
        let service = FakeMemoriesService()
        service.stored = [
            makeMemory("g", scope: .global, updatedAt: 20),
            makeMemory("p", scope: .project, projectID: "p1", updatedAt: 10),
        ]
        let model = MemoriesModel(service: service)
        await model.load()

        await model.setFilter(.project("p1"))

        #expect(model.filter == .project("p1"))
        #expect(model.memories.map(\.id) == ["p"])
        #expect(service.listedFilters.last == .project("p1"))
    }

    @Test("narrowing away from the open memory opens the newest one still listed")
    func filterMovesTheSelectionRatherThanBlankingIt() async {
        let service = FakeMemoriesService()
        service.stored = [
            makeMemory("g", scope: .global, updatedAt: 20),
            makeMemory("p", scope: .project, projectID: "p1", updatedAt: 10),
        ]
        let model = MemoriesModel(service: service)
        await model.load()
        #expect(model.selection == "g")

        await model.setFilter(.project("p1"))

        #expect(model.selection == "p")
    }

    @Test("the scope picker never offers the default project")
    func scopePickerExcludesDefault() async {
        let service = FakeMemoriesService()
        service.stored = [makeMemory("a", scope: .project, projectID: "default")]
        service.projects = [
            makeProject("p1", name: "Work"),
            makeProject("default", name: "default", isDefault: true),
        ]
        let model = MemoriesModel(service: service)

        await model.load()

        #expect(model.scopeProjects.map(\.id) == ["p1"])
        #expect(model.selectedDefaultProjectScope == "default")
        // The row says what the picker says.
        let memory = model.memories[0]
        #expect(MemoryListRow.scopeLabel(memory) { model.projectName(for: $0) } == "No project")
    }
}
