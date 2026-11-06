// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import OrchestratorClient
@testable import SottoWorkspace
import Testing

/// A note edit or delete that fails: a note gone since the pane read it re-reads the list,
/// and an error from an earlier action never stands in for this one's.
@MainActor
@Suite("Project note writes")
struct ProjectNoteWriteTests {
    @Test("editing a note that is gone re-reads the notes, keeping the error")
    func editOfAGoneNoteRefreshes() async {
        let service = FakeProjectsService()
        service.projects = [makeProject("p1", name: "Work")]
        service.notes["p1"] = NotesView(notes: [makeNote("n1", chatID: "a")], tokensUsed: 5, tokenCap: 600)
        let model = ProjectsModel(service: service)
        await model.load()
        // Extraction dropped the note since the pane read it.
        service.notes["p1"] = NotesView(notes: [makeNote("n2", chatID: "a")], tokensUsed: 5, tokenCap: 600)
        service.editNoteFailure = OrchestratorError.api(
            status: 404, message: "unknown note: n1", type: "not_found", param: "note_id", code: "not_found"
        )

        let saved = await model.editNote(id: "n1", content: "New text.")

        #expect(!saved)
        #expect(service.notesRequests == ["p1", "p1"])
        #expect(model.noteGroups.first?.notes.map(\.id) == ["n2"])
        #expect(model.errorMessage == "unknown note: n1")
    }

    @Test("deleting a note that is gone re-reads the notes")
    func deleteOfAGoneNoteRefreshes() async {
        let service = FakeProjectsService()
        service.projects = [makeProject("p1", name: "Work")]
        service.notes["p1"] = NotesView(notes: [makeNote("n1", chatID: "a")], tokensUsed: 5, tokenCap: 600)
        let model = ProjectsModel(service: service)
        await model.load()
        service.notes["p1"] = NotesView(notes: [], tokensUsed: 0, tokenCap: 600)
        service.deleteNoteFailure = OrchestratorError.api(
            status: 404, message: "unknown note: n1", type: "not_found", param: "note_id", code: "not_found"
        )

        await model.deleteNote(id: "n1")

        #expect(model.noteGroups.isEmpty)
        #expect(model.errorMessage == "unknown note: n1")
    }

    @Test("a note write that cannot reach the brain leaves the list as it was")
    func unreachableNoteWriteKeepsTheList() async {
        let service = FakeProjectsService()
        service.projects = [makeProject("p1", name: "Work")]
        service.notes["p1"] = NotesView(notes: [makeNote("n1", chatID: "a")], tokensUsed: 5, tokenCap: 600)
        let model = ProjectsModel(service: service)
        await model.load()
        service.deleteNoteFailure = OrchestratorError.transport("connection refused")

        await model.deleteNote(id: "n1")

        #expect(service.notesRequests == ["p1"])
        #expect(model.noteGroups.first?.notes.map(\.id) == ["n1"])
    }

    @Test("an edit that cannot run never shows an earlier, unrelated error")
    func editClearsAStaleError() async {
        let service = FakeProjectsService()
        let model = ProjectsModel(service: service)
        await model.create(name: "default")
        #expect(model.errorMessage != nil)

        let saved = await model.editNote(id: "n1", content: "Text.")

        #expect(!saved)
        #expect(model.errorMessage == nil)
    }
}
