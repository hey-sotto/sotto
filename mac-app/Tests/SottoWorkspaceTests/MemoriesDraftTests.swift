// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import OrchestratorClient
@testable import SottoWorkspace
import Testing

/// The draft state machine, which is where a memory surface can quietly destroy data:
/// the text is injected verbatim into later turns, so reverting or discarding an edit is
/// not a cosmetic bug.
@MainActor
@Suite("Memories drafts")
struct MemoriesDraftTests {
    @Test("a memory edited elsewhere re-seeds a clean draft instead of arming Save with stale text")
    func remoteEditReSeedsACleanDraft() async {
        let service = FakeMemoriesService()
        service.stored = [makeMemory("a", content: "Old", updatedAt: 10)]
        let model = MemoriesModel(service: service)
        await model.load()
        #expect(model.contentDraft == "Old")

        // The phone, or a confirmed capture, rewrote it between reads.
        service.stored = [makeMemory("a", content: "New from the phone", updatedAt: 11)]
        await model.load()

        // Left stale, Save would light up on its own and pressing it would PATCH the old
        // text back over the newer one, re-embedding it in the process.
        #expect(model.contentDraft == "New from the phone")
        #expect(model.hasUnsavedContent == false)
    }

    @Test("a remote edit does not overwrite text the human has actually typed")
    func remoteEditYieldsToATypedDraft() async {
        let service = FakeMemoriesService()
        service.stored = [makeMemory("a", content: "Old", updatedAt: 10)]
        let model = MemoriesModel(service: service)
        await model.load()

        model.contentDraft = "Mine, unsaved"
        service.stored = [makeMemory("a", content: "Theirs", updatedAt: 11)]
        await model.load()

        #expect(model.contentDraft == "Mine, unsaved")
        #expect(model.hasUnsavedContent)
    }

    @Test("keystrokes typed while a save is in flight survive it")
    func keystrokesDuringASaveAreKept() async {
        let service = FakeMemoriesService()
        service.stored = [makeMemory("a", content: "v0", updatedAt: 10)]
        let model = MemoriesModel(service: service)
        await model.load()

        model.contentDraft = "v1"
        service.parksUpdate = true
        let save = Task { await model.saveContent() }
        await Task.yield()
        // The editor stays editable during the round trip (only Save is disabled), and a
        // re-embed makes that round trip long enough to type in.
        model.contentDraft = "v1 plus more"
        service.releaseUpdate()
        await save.value

        #expect(model.contentDraft == "v1 plus more")
        #expect(model.hasUnsavedContent)
    }

    @Test("a draft survives the open memory being filtered out of the list")
    func draftSurvivesAFilterNarrowing() async {
        let service = FakeMemoriesService()
        service.stored = [makeMemory("p", content: "Proj", scope: .project, projectID: "p1", updatedAt: 10)]
        service.projects = [makeProject("p1", name: "Work")]
        let model = MemoriesModel(service: service)
        await model.load()

        model.contentDraft = "Proj, heavily edited"
        await model.setFilter(.global)
        await model.setFilter(.all)
        await model.select("p")

        // Clicking another row already parks the draft; narrowing the filter must not be
        // the one path that silently drops it.
        #expect(model.contentDraft == "Proj, heavily edited")
    }

    @Test("adding a memory outside the active filter moves the filter to where it landed")
    func addOutsideTheFilterFollowsTheNewMemory() async {
        let service = FakeMemoriesService()
        service.projects = [makeProject("p1", name: "Work")]
        let model = MemoriesModel(service: service)
        await model.load()
        await model.setFilter(.global)

        await model.add(content: "Deploy window is Tuesdays.", scope: .project("p1"))

        // Otherwise the sheet closes on a successful write with nothing on screen to show
        // for it, and the natural next move is to type the memory a second time.
        #expect(model.filter == .project("p1"))
        #expect(model.memories.map(\.content) == ["Deploy window is Tuesdays."])
        #expect(model.selection == model.memories.first?.id)
    }
}
