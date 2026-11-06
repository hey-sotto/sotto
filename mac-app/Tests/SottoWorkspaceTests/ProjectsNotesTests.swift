// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import OrchestratorClient
@testable import SottoWorkspace
import Testing

/// The Projects pane's chat-organization half: the default project kept out of the
/// list, the notes grouped by their source chat with the meter, note edits and deletes,
/// and the shared or private tag on a project's chats.
@MainActor
@Suite("Projects notes")
struct ProjectsNotesTests {
    @Test("the default project never shows as a project")
    func defaultProjectExcluded() async {
        let service = FakeProjectsService()
        service.projects = [
            makeProject("default", name: "default", createdAt: 30, isDefault: true),
            makeProject("work", name: "Work", createdAt: 20),
        ]
        let model = ProjectsModel(service: service)

        await model.load()

        #expect(model.projects.map(\.id) == ["work"])
        #expect(model.selection == "work")
    }

    @Test("notes group by source chat, newest group first, newest note first")
    func notesGroupedByChatNewestFirst() {
        let notes = [
            makeNote("n1", chatID: "a", chatTitle: "Launch", createdAt: 1),
            makeNote("n2", chatID: "b", chatTitle: "Budget", createdAt: 2),
            makeNote("n3", chatID: "a", chatTitle: "Launch", createdAt: 5),
            makeNote("n4", chatID: nil, createdAt: 3),
            makeNote("n5", chatID: "b", chatTitle: "Budget", createdAt: 4),
        ]

        let groups = groupNotes(notes)

        #expect(groups.map(\.chatID) == ["a", "b", nil])
        #expect(groups.map(\.count) == [2, 2, 1])
        #expect(groups.map(\.latest) == [5, 4, 3])
        #expect(groups.map(\.chatTitle) == ["Launch", "Budget", nil])
        #expect(groups[0].notes.map(\.id) == ["n3", "n1"])
        #expect(groups[1].notes.map(\.id) == ["n5", "n2"])
    }

    @Test("opening a project reads its notes and the meter")
    func openReadsNotes() async {
        let service = FakeProjectsService()
        service.projects = [makeProject("p1", name: "Work")]
        service.notes["p1"] = NotesView(
            notes: [
                makeNote("n1", chatID: "a", chatTitle: "Launch", createdAt: 1),
                makeNote("n2", chatID: "b", chatTitle: "Budget", createdAt: 2),
            ],
            tokensUsed: 41,
            tokenCap: 600
        )
        let model = ProjectsModel(service: service)

        await model.load()

        #expect(model.noteGroups.map(\.chatID) == ["b", "a"])
        #expect(model.notesMeterText == "Notes use 41 of 600 tokens")
    }

    @Test("editing a note re-reads the notes so the meter follows")
    func editNoteRefreshes() async {
        let service = FakeProjectsService()
        service.projects = [makeProject("p1", name: "Work")]
        service.notes["p1"] = NotesView(
            notes: [makeNote("n1", chatID: "a", chatTitle: "Launch", content: "Old.", createdAt: 1)],
            tokensUsed: 10,
            tokenCap: 600
        )
        let model = ProjectsModel(service: service)
        await model.load()

        await model.editNote(id: "n1", content: "  The launch moved to June, and QA starts May 2.  ")

        #expect(service.noteEdits.map(\.content) == ["The launch moved to June, and QA starts May 2."])
        #expect(service.notesRequests == ["p1", "p1"])
        #expect(model.noteGroups.first?.notes.first?.content == "The launch moved to June, and QA starts May 2.")
        #expect(model.notesMeterText == "Notes use 21 of 600 tokens")
        #expect(model.errorMessage == nil)
    }

    @Test("a blank edit is refused rather than sent")
    func blankEditRefused() async {
        let service = FakeProjectsService()
        service.projects = [makeProject("p1", name: "Work")]
        service.notes["p1"] = NotesView(notes: [makeNote("n1", chatID: "a")], tokensUsed: 5, tokenCap: 600)
        let model = ProjectsModel(service: service)
        await model.load()

        await model.editNote(id: "n1", content: "   ")

        #expect(service.noteEdits.isEmpty)
    }

    @Test("deleting a note removes it and re-reads the meter")
    func deleteNoteRefreshes() async {
        let service = FakeProjectsService()
        service.projects = [makeProject("p1", name: "Work")]
        service.notes["p1"] = NotesView(
            notes: [makeNote("n1", chatID: "a", createdAt: 1), makeNote("n2", chatID: "a", createdAt: 2)],
            tokensUsed: 20,
            tokenCap: 600
        )
        let model = ProjectsModel(service: service)
        await model.load()

        await model.deleteNote(id: "n2")

        #expect(service.deletedNotes == ["n2"])
        #expect(model.noteGroups.first?.notes.map(\.id) == ["n1"])
        #expect(model.notesMeterText == "Notes use 10 of 600 tokens")
    }

    @Test("a brain without the notes route shows a quiet notice, not an error")
    func olderBrainNotes() async {
        let service = FakeProjectsService()
        service.projects = [makeProject("p1", name: "Work")]
        service.notesFailure = OrchestratorError.api(
            status: 404, message: "Not Found", type: nil, param: nil, code: nil
        )
        let model = ProjectsModel(service: service)

        await model.load()

        #expect(model.noteGroups.isEmpty)
        #expect(model.notesMeterText == nil)
        #expect(model.notesNotice != nil)
        #expect(model.errorMessage == nil)
    }

    @Test("a project's chats are tagged shared or private")
    func chatShareTags() {
        #expect(ProjectDetailView.shareTag(makeChat("a", shared: true)) == "Shared")
        #expect(ProjectDetailView.shareTag(makeChat("b")) == "Private")
    }

    @Test("the note dot sits centered on the first line of its text")
    func noteDotCentersOnFirstLine() {
        #expect(NoteRowMetrics.dotTopPadding(lineHeight: 16, dotSize: 6) == 5)
        #expect(NoteRowMetrics.dotTopPadding(lineHeight: 4, dotSize: 6) == 0)
        #expect(NoteRowMetrics.lineHeight(forBodySize: 12) > 12)
    }
}
