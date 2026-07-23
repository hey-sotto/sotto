// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import OrchestratorClient
@testable import SottoWorkspace
import Testing

@MainActor
@Suite("Memories writes")
struct MemoriesWriteTests {
    // MARK: - Add

    @Test("adding a memory stores it, opens it, and does not embed client-side")
    func addStoresAndOpens() async {
        let service = FakeMemoriesService()
        let model = MemoriesModel(service: service)
        await model.load()

        await model.add(content: "  Prefers 24-hour time.  ", scope: .global)

        #expect(service.created.count == 1)
        // Trimmed on the way out, the way the store trims on write.
        #expect(service.created.first?.content == "Prefers 24-hour time.")
        #expect(model.memories.first?.content == "Prefers 24-hour time.")
        #expect(model.selection == model.memories.first?.id)
        #expect(model.errorMessage == nil)
    }

    @Test("a blank memory is refused here rather than sent for a 422")
    func addRefusesBlankContent() async {
        let service = FakeMemoriesService()
        let model = MemoriesModel(service: service)

        await model.add(content: "   \n ", scope: .global)

        #expect(service.created.isEmpty)
        #expect(model.errorMessage == nil)
    }

    @Test("a failed create leaves the list alone and reports why")
    func addFailure() async {
        let service = FakeMemoriesService()
        service.createFailure = OrchestratorError.api(
            status: 422, message: "content too long", type: "invalid_request_error",
            param: "content", code: "content_too_long"
        )
        let model = MemoriesModel(service: service)
        await model.load()

        await model.add(content: "way too much", scope: .global)

        #expect(model.memories.isEmpty)
        #expect(model.errorMessage == "content too long")
        #expect(model.phase == .idle)
    }

    // MARK: - Edit

    @Test("the content draft is local until saved, then re-seeded from what was stored")
    func savingContentWritesThrough() async {
        let service = FakeMemoriesService()
        service.stored = [makeMemory("a", content: "Old", updatedAt: 10)]
        let model = MemoriesModel(service: service)
        await model.load()

        model.contentDraft = "  New  "
        #expect(model.hasUnsavedContent)
        #expect(service.edits.isEmpty)

        await model.saveContent()

        #expect(service.edits.map(\.id) == ["a"])
        #expect(service.edits.first?.edit.content == "New")
        #expect(model.contentDraft == "New")
        #expect(model.hasUnsavedContent == false)
    }

    @Test("a draft that matches what is stored is not written")
    func savingAnUnchangedDraftIsANoOp() async {
        let service = FakeMemoriesService()
        service.stored = [makeMemory("a", content: "Same", updatedAt: 10)]
        let model = MemoriesModel(service: service)
        await model.load()

        model.contentDraft = "Same\n"
        await model.saveContent()

        #expect(service.edits.isEmpty)
    }

    @Test("a blank draft is refused: a memory with no content is not a thing to store")
    func savingABlankDraftIsRefused() async {
        let service = FakeMemoriesService()
        service.stored = [makeMemory("a", content: "Something", updatedAt: 10)]
        let model = MemoriesModel(service: service)
        await model.load()

        model.contentDraft = "   "
        await model.saveContent()

        #expect(service.edits.isEmpty)
        #expect(model.errorMessage != nil)
    }

    @Test("a failed save leaves the typed text exactly where it was")
    func failedSaveKeepsTheDraft() async {
        let service = FakeMemoriesService()
        service.stored = [makeMemory("a", content: "Old", updatedAt: 10)]
        service.updateFailure = OrchestratorError.transport("connection refused")
        let model = MemoriesModel(service: service)
        await model.load()

        model.contentDraft = "New"
        await model.saveContent()

        #expect(model.contentDraft == "New")
        #expect(model.errorMessage?.contains("connection refused") == true)
    }

    @Test("switching memories parks an unsaved draft instead of discarding it")
    func draftsSurviveASwitch() async {
        let service = FakeMemoriesService()
        service.stored = [makeMemory("a", content: "A", updatedAt: 20), makeMemory("b", content: "B", updatedAt: 10)]
        let model = MemoriesModel(service: service)
        await model.load()

        model.contentDraft = "A, edited"
        await model.select("b")
        #expect(model.contentDraft == "B")
        await model.select("a")

        #expect(model.contentDraft == "A, edited")
    }

    @Test("moving a memory into a project sends scope and project as one edit")
    func moveScopeCarriesTheProject() async {
        let service = FakeMemoriesService()
        service.stored = [makeMemory("a", scope: .global, updatedAt: 10)]
        service.projects = [makeProject("p1", name: "Work")]
        let model = MemoriesModel(service: service)
        await model.load()

        await model.move(to: .project("p1"))

        #expect(service.edits.first?.edit.scope == .project("p1"))
        #expect(model.memories.first?.scope == .project)
        #expect(model.memories.first?.projectID == "p1")
    }

    @Test("moving a memory out of scope of the active filter drops it from the list")
    func moveOutOfTheActiveFilter() async {
        let service = FakeMemoriesService()
        service.stored = [makeMemory("a", scope: .global, updatedAt: 10)]
        service.projects = [makeProject("p1", name: "Work")]
        let model = MemoriesModel(service: service)
        await model.load()
        await model.setFilter(.global)

        await model.move(to: .project("p1"))

        #expect(model.memories.isEmpty)
        #expect(model.selection == nil)
    }

    @Test("pinning is a one-field edit that survives in the list")
    func pinning() async {
        let service = FakeMemoriesService()
        service.stored = [makeMemory("a", updatedAt: 10)]
        let model = MemoriesModel(service: service)
        await model.load()

        await model.setPinned(true)

        #expect(service.edits.first?.edit.pinned == true)
        #expect(service.edits.first?.edit.content == nil)
        #expect(model.memories.first?.pinned == true)
    }

    // MARK: - Forget

    @Test("forgetting removes the row and closes it when it was open")
    func forgetRemovesAndCloses() async {
        let service = FakeMemoriesService()
        service.stored = [makeMemory("a", updatedAt: 20), makeMemory("b", updatedAt: 10)]
        let model = MemoriesModel(service: service)
        await model.load()

        await model.forget(id: "a")

        #expect(service.deleted == ["a"])
        #expect(model.memories.map(\.id) == ["b"])
        #expect(model.selection == nil)
        #expect(model.contentDraft.isEmpty)
    }

    @Test("a failed forget keeps the row: nothing was actually deleted")
    func forgetFailureKeepsTheRow() async {
        let service = FakeMemoriesService()
        service.stored = [makeMemory("a", updatedAt: 20)]
        service.deleteFailure = OrchestratorError.transport("connection refused")
        let model = MemoriesModel(service: service)
        await model.load()

        await model.forget(id: "a")

        #expect(model.memories.map(\.id) == ["a"])
        #expect(model.errorMessage?.contains("connection refused") == true)
        #expect(model.phase == .idle)
    }

    @Test("forgetting a memory that is not the open one leaves the open one open")
    func forgetKeepsAnUnrelatedSelection() async {
        let service = FakeMemoriesService()
        service.stored = [makeMemory("a", updatedAt: 20), makeMemory("b", updatedAt: 10)]
        let model = MemoriesModel(service: service)
        await model.load()

        await model.forget(id: "b")

        #expect(model.selection == "a")
    }

    // MARK: - Races

    @Test("a late listing does not overwrite the filter the human switched to")
    func staleListingIsDropped() async {
        let service = FakeMemoriesService()
        service.stored = [
            makeMemory("g", scope: .global, updatedAt: 20),
            makeMemory("p", scope: .project, projectID: "p1", updatedAt: 10),
        ]
        let model = MemoriesModel(service: service)
        service.parksListing = true
        let first = Task { await model.setFilter(.global) }
        await Task.yield()
        service.parksListing = false
        await model.setFilter(.project("p1"))
        service.releaseListing()
        await first.value

        #expect(model.filter == .project("p1"))
        #expect(model.memories.map(\.id) == ["p"])
    }

    // MARK: - Naming

    @Test("a project-scoped memory names its project, and says so when the name is gone")
    func projectNames() async {
        let service = FakeMemoriesService()
        service.stored = [
            makeMemory("a", scope: .project, projectID: "p1"),
            makeMemory("b", scope: .project, projectID: "gone"),
        ]
        service.projects = [makeProject("p1", name: "Work")]
        let model = MemoriesModel(service: service)
        await model.load()

        #expect(model.projectName(for: "p1") == "Work")
        // A memory whose project was deleted survives the non-atomic cascade
        // (data-and-rest.md 4.12), and this pane is where it gets forgotten, so it
        // must render as something the human can act on rather than vanish.
        #expect(model.projectName(for: "gone") == nil)
    }
}
