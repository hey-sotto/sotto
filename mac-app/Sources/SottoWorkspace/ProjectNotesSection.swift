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
    @State private var editingNote: ProjectNote?
    @State private var noteDraft = ""
    @State private var deletingNote: ProjectNote?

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
                Text(Self.groupTitle(group))
                    .font(SottoFont.body(size: 12, weight: .semibold))
                    .foregroundStyle(SottoColor.mint)
                    .lineLimit(1)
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
    private func noteRow(_ note: ProjectNote) -> some View {
        let lineHeight = NoteRowMetrics.lineHeight(forBodySize: NoteRowMetrics.bodySize)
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
                .font(SottoFont.body(size: NoteRowMetrics.bodySize))
                .foregroundStyle(SottoColor.mint)
                .fixedSize(horizontal: false, vertical: true)
                .frame(maxWidth: .infinity, alignment: .leading)
                .textSelection(.enabled)
            Button("Edit") {
                noteDraft = note.content
                editingNote = note
            }
            .buttonStyle(.plain)
            .font(SottoFont.body(size: 11))
            .foregroundStyle(SottoColor.amber)
            Button("Delete") { deletingNote = note }
                .buttonStyle(.plain)
                .font(SottoFont.body(size: 11))
                .foregroundStyle(SottoColor.peach)
        }
        .contextMenu {
            Button("Edit") {
                noteDraft = note.content
                editingNote = note
            }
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
            HStack {
                Spacer()
                Button("Cancel") { editingNote = nil }
                Button("Save") {
                    let content = noteDraft
                    editingNote = nil
                    Task { await model.editNote(id: note.id, content: content) }
                }
                .buttonStyle(.borderedProminent)
                .tint(SottoColor.amber)
                .disabled(noteDraft.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
            }
        }
        .padding(20)
        .frame(width: 420)
        .background(SottoColor.surface0)
        .preferredColorScheme(.dark)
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
