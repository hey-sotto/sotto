// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import Foundation
import OrchestratorClient
import SottoDesign
import SwiftUI

/// The open project's notes: the meter, then one group per source chat (its title, how
/// many notes it wrote, and when the newest was written), each note under it with a
/// teal dot centered on its first line and its Edit and Delete actions.
///
/// The note editor and the delete confirmation are this view's own, since nothing else
/// acts on a note.
struct ProjectNotesSection: View {
    @ObservedObject var model: ProjectsModel
    /// Opens a note group's source chat in the Chats section, or nil when there is none.
    var onOpenChat: ((String) -> Void)?
    @State private var editingNote: ProjectNote?
    @State private var noteDraft = ""
    @State private var noteError: String?
    @State private var isSavingNote = false
    @State private var deletingNote: ProjectNote?
    /// The note text's point size, scaled with Dynamic Type on the 12 pt ramp.
    @ScaledMetric(relativeTo: NoteRowMetrics.textStyle) private var noteSize = NoteRowMetrics.bodySize

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            Text("Short notes from this project's shared chats. Every chat in the project reads them.")
                .font(SottoFont.body(size: 11))
                .foregroundStyle(SottoColor.slate)
            if let meter = model.notesMeterText, let view = model.notesView {
                VStack(alignment: .leading, spacing: 4) {
                    ProgressView(
                        value: Double(min(view.tokensUsed, view.tokenCap)),
                        total: Double(max(view.tokenCap, 1))
                    )
                    .tint(SottoColor.teal)
                    .accessibilityHidden(true)
                    Text(meter)
                        .font(SottoFont.body(size: 11))
                        .foregroundStyle(SottoColor.slate)
                }
            }
            if let notice = model.notesNotice {
                Text(notice)
                    .font(SottoFont.body(size: 11))
                    .foregroundStyle(SottoColor.peach)
            } else if model.noteGroups.isEmpty {
                Text("No notes yet. Notes come from the chats marked shared below.")
                    .font(SottoFont.body(size: 12))
                    .foregroundStyle(SottoColor.slateDim)
            } else {
                VStack(alignment: .leading, spacing: 14) {
                    ForEach(model.noteGroups) { group in
                        noteGroup(group)
                    }
                }
            }
        }
        .sheet(item: $editingNote) { note in
            noteEditor(note)
        }
        .confirmationDialog(
            "Delete this note?",
            isPresented: Binding(get: { deletingNote != nil }, set: {
                if !$0 {
                    deletingNote = nil
                }
            }),
            presenting: deletingNote
        ) { note in
            Button("Delete", role: .destructive) {
                deletingNote = nil
                Task { await model.deleteNote(id: note.id) }
            }
            Button("Cancel", role: .cancel) { deletingNote = nil }
        } message: { _ in
            Text("Sotto will not write this note again.")
        }
    }

    private func noteGroup(_ group: NoteGroup) -> some View {
        VStack(alignment: .leading, spacing: 6) {
            HStack(alignment: .firstTextBaseline, spacing: 8) {
                groupTitle(group)
                Text(Self.groupSummary(group))
                    .font(SottoFont.body(size: 11))
                    .foregroundStyle(SottoColor.slate)
                    .lineLimit(1)
            }
            .accessibilityElement(children: .combine)
            .sottoHeading()
            ForEach(group.notes) { note in
                noteRow(note)
            }
        }
    }

    /// One note: a teal dot centered on the first line of its text, then the text, then
    /// its Edit and Delete actions.
    /// A group's heading. With a source chat and somewhere to open it, it is a link to
    /// that chat; otherwise plain text.
    @ViewBuilder
    private func groupTitle(_ group: NoteGroup) -> some View {
        let title = Text(Self.groupTitle(group))
            .font(SottoFont.body(size: 12, weight: .semibold))
            .lineLimit(1)
        if let chatID = group.chatID, let onOpenChat {
            Button {
                onOpenChat(chatID)
            } label: {
                title.foregroundStyle(SottoColor.amber)
            }
            .buttonStyle(.plain)
            .accessibilityHint("Opens the chat")
        } else {
            title.foregroundStyle(SottoColor.mint)
        }
    }

    private func noteRow(_ note: ProjectNote) -> some View {
        let lineHeight = NoteRowMetrics.lineHeight(forBodySize: noteSize)
        return HStack(alignment: .top, spacing: 10) {
            Circle()
                .fill(SottoColor.teal)
                .frame(width: NoteRowMetrics.dotSize, height: NoteRowMetrics.dotSize)
                .padding(
                    .top,
                    NoteRowMetrics.dotTopPadding(lineHeight: lineHeight, dotSize: NoteRowMetrics.dotSize)
                )
                .accessibilityHidden(true)
            Text(note.content)
                .font(NoteRowMetrics.font(size: noteSize))
                .foregroundStyle(SottoColor.mint)
                .fixedSize(horizontal: false, vertical: true)
                .frame(maxWidth: .infinity, alignment: .leading)
                .textSelection(.enabled)
            Button("Edit") { beginEditing(note) }
                .buttonStyle(.plain)
                .font(SottoFont.body(size: 11))
                .foregroundStyle(SottoColor.amber)
                .accessibilityLabel(Self.actionLabel("Edit", note))
            Button("Delete") { deletingNote = note }
                .buttonStyle(.plain)
                .font(SottoFont.body(size: 11))
                .foregroundStyle(SottoColor.peach)
                .accessibilityLabel(Self.actionLabel("Delete", note))
        }
        .contextMenu {
            Button("Edit") { beginEditing(note) }
            Button("Delete", role: .destructive) { deletingNote = note }
        }
    }

    private func noteEditor(_ note: ProjectNote) -> some View {
        VStack(alignment: .leading, spacing: 14) {
            Text("Edit note")
                .font(SottoFont.heading(size: 16))
                .foregroundStyle(SottoColor.mint)
                .sottoHeading()
            Text("Sotto never rewrites a note you edited.")
                .font(SottoFont.body(size: 11))
                .foregroundStyle(SottoColor.slate)
            TextField("Note", text: $noteDraft, axis: .vertical)
                .textFieldStyle(.roundedBorder)
                .font(SottoFont.body(size: 13))
                .lineLimit(2 ... 6)
            Text(Self.lengthLabel(noteDraft))
                .font(SottoFont.body(size: 11))
                .foregroundStyle(Self.isOverLimit(noteDraft) ? SottoColor.peach : SottoColor.slate)
            if let noteError {
                Text(noteError)
                    .font(SottoFont.body(size: 11))
                    .foregroundStyle(SottoColor.peach)
                    .fixedSize(horizontal: false, vertical: true)
            }
            HStack {
                Spacer()
                Button("Cancel") { editingNote = nil }
                Button("Save") { save(note) }
                    .buttonStyle(.borderedProminent)
                    .tint(SottoColor.amber)
                    .disabled(!Self.canSave(noteDraft) || isSavingNote)
            }
        }
        .padding(20)
        .frame(width: 420)
        .background(SottoColor.surface0)
        .preferredColorScheme(.dark)
    }

    private func beginEditing(_ note: ProjectNote) {
        noteDraft = note.content
        noteError = nil
        editingNote = note
    }

    /// Saves the draft, keeping the sheet (and the owner's text) open until the write
    /// lands, and showing why when it does not.
    private func save(_ note: ProjectNote) {
        let content = noteDraft
        isSavingNote = true
        noteError = nil
        Task {
            let saved = await model.editNote(id: note.id, content: content)
            isSavingNote = false
            if saved {
                editingNote = nil
            } else {
                noteError = model.errorMessage ?? "The note could not be saved."
            }
        }
    }

    /// The draft's length against the limit, the way the server counts it.
    static func lengthLabel(_ draft: String) -> String {
        "\(ProjectsModel.noteLength(draft)) of \(ProjectsModel.noteContentLimit) characters"
    }

    /// Whether the draft is over the limit.
    static func isOverLimit(_ draft: String) -> Bool {
        ProjectsModel.noteLength(draft) > ProjectsModel.noteContentLimit
    }

    /// Whether the draft can be saved: not blank and within the limit.
    static func canSave(_ draft: String) -> Bool {
        let length = ProjectsModel.noteLength(draft)
        return length > 0 && length <= ProjectsModel.noteContentLimit
    }

    /// A note action's spoken label, carrying the note's opening words so a screen
    /// reader can tell one row's Edit from the next.
    static func actionLabel(_ action: String, _ note: ProjectNote) -> String {
        let text = ProjectsModel.normalizedNote(note.content)
        let limit = 40
        guard text.count > limit else {
            return "\(action) note: \(text)"
        }
        let cut = text.prefix(limit).trimmingCharacters(in: .whitespaces)
        return "\(action) note: \(cut)..."
    }

    /// A group's heading: its source chat's title, or a stand-in.
    static func groupTitle(_ group: NoteGroup) -> String {
        guard group.chatID != nil else {
            return "No source chat"
        }
        guard let title = group.chatTitle?.trimmingCharacters(in: .whitespacesAndNewlines), !title.isEmpty else {
            return "Untitled chat"
        }
        return title
    }

    /// A group's count and the date of its newest note.
    static func groupSummary(_ group: NoteGroup) -> String {
        let count = group.count == 1 ? "1 note" : "\(group.count) notes"
        let formatter = DateFormatter()
        formatter.dateStyle = .medium
        formatter.timeStyle = .none
        return "\(count), \(formatter.string(from: Date(timeIntervalSince1970: group.latest)))"
    }
}
