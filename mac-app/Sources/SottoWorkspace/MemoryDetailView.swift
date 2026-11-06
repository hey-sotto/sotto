// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import Foundation
import OrchestratorClient
import SottoDesign
import SwiftUI

/// The right half of the Memory pane: the open memory's text, the scope that decides
/// which chats can see it, and what the store knows about how it has been used.
///
/// Forget arrives as a closure because the confirmation dialog it drives belongs to the
/// pane, which owns the list the delete also acts on.
struct MemoryDetailView: View {
    @ObservedObject var model: MemoriesModel
    let onForget: (Memory) -> Void

    var body: some View {
        VStack(spacing: 0) {
            if let memory = model.selectedMemory {
                ScrollView {
                    VStack(alignment: .leading, spacing: 22) {
                        header(memory)
                        contentSection
                        scopeSection(memory)
                        factsSection(memory)
                    }
                    .padding(24)
                    .frame(maxWidth: .infinity, alignment: .leading)
                }
            } else {
                SectionPlaceholder(
                    systemImage: "brain",
                    title: "Nothing open",
                    blurb: "Pick a memory to see what Sotto remembers, and change or forget it."
                )
            }
            if let message = model.errorMessage {
                errorBanner(message)
            }
        }
    }

    private func header(_ memory: Memory) -> some View {
        HStack(alignment: .firstTextBaseline) {
            Text(MemoryDetailView.sourceLabel(memory.source))
                .font(SottoFont.heading(size: 16))
                .foregroundStyle(SottoColor.mint)
                .sottoHeading()
            Spacer()
            Button(memory.pinned ? "Unpin" : "Pin") {
                Task { await model.setPinned(!memory.pinned) }
            }
            .buttonStyle(.plain)
            .font(SottoFont.body(size: 12))
            .foregroundStyle(SottoColor.amber)
            .disabled(model.phase == .saving)
            Button("Forget") { onForget(memory) }
                .buttonStyle(.plain)
                .font(SottoFont.body(size: 12))
                .foregroundStyle(SottoColor.peach)
        }
    }

    private var contentSection: some View {
        VStack(alignment: .leading, spacing: 8) {
            sectionTitle("What Sotto remembers")
            Text("Injected verbatim into any turn it is recalled in. Plain prose, no markdown.")
                .font(SottoFont.body(size: 11))
                .foregroundStyle(SottoColor.slate)
            TextEditor(text: $model.contentDraft)
                .font(SottoFont.body(size: 12))
                .foregroundStyle(SottoColor.mint)
                .scrollContentBackground(.hidden)
                .frame(minHeight: 90)
                .padding(8)
                .background(
                    RoundedRectangle(cornerRadius: 7, style: .continuous)
                        .fill(SottoColor.surface1)
                )
            HStack {
                Text("Saving re-embeds this memory, so it changes what recall can find.")
                    .font(SottoFont.body(size: 11))
                    .foregroundStyle(SottoColor.slateDim)
                Spacer()
                // Enabled only on a real change: a memory is read into later, unrelated
                // turns, so an always-live Save invites writing a half-typed one.
                Button("Save") {
                    Task { await model.saveContent() }
                }
                .buttonStyle(.borderedProminent)
                .tint(SottoColor.amber)
                .disabled(!model.hasUnsavedContent || model.phase == .saving)
            }
        }
    }

    private func scopeSection(_ memory: Memory) -> some View {
        VStack(alignment: .leading, spacing: 8) {
            sectionTitle("Who can recall it")
            Text(
                "A project memory is never a candidate outside that project, and a chat "
                    + "with no project sees only the everywhere ones."
            )
            .font(SottoFont.body(size: 11))
            .foregroundStyle(SottoColor.slate)
            Picker("Scope", selection: scopeBinding) {
                Text("Everywhere").tag(MemoryScopeAssignment.global)
                ForEach(model.scopeProjects) { project in
                    Text(project.name).tag(MemoryScopeAssignment.project(project.id))
                }
                if let defaultID = model.selectedDefaultProjectScope {
                    Text("No project").tag(MemoryScopeAssignment.project(defaultID))
                }
            }
            .labelsHidden()
            .pickerStyle(.menu)
            .tint(SottoColor.amber)
            .disabled(model.phase == .saving)
            if MemoryDetailView.isOrphaned(memory, projectName: { model.projectName(for: $0) }) {
                // The row survived a project delete (the cascade is not atomic across the
                // two stores), so it is unreachable by recall and only forgettable here.
                Text("Its project is gone, so nothing can recall it. Move it or forget it.")
                    .font(SottoFont.body(size: 11))
                    .foregroundStyle(SottoColor.peach)
            }
        }
    }

    private func factsSection(_ memory: Memory) -> some View {
        VStack(alignment: .leading, spacing: 6) {
            sectionTitle("Track record")
            fact("Recalled", MemoryListRow.usageSummary(memory))
            fact("Last recalled", MemoryDetailView.timestampLabel(memory.lastUsedAt) ?? "Never")
            fact("Added", MemoryDetailView.timestampLabel(memory.createdAt) ?? "Unknown")
            fact("Last edited", MemoryDetailView.timestampLabel(memory.updatedAt) ?? "Unknown")
            fact(
                "Pinned",
                memory.pinned ? "Yes, so retention never expires it" : "No, retention may expire it"
            )
            if MemoryDetailView.isAwaitingReembed(memory) {
                fact("Vector", "Awaiting a re-embed, so recall may not find it yet")
            }
        }
    }

    private func fact(_ label: String, _ value: String) -> some View {
        HStack(alignment: .firstTextBaseline, spacing: 8) {
            Text(label)
                .font(SottoFont.body(size: 11))
                .foregroundStyle(SottoColor.slate)
                .frame(width: 96, alignment: .leading)
            Text(value)
                .font(SottoFont.body(size: 11))
                .foregroundStyle(SottoColor.mint)
        }
    }

    /// Binds the scope picker to a single coupled move, so the two halves of the
    /// scope/project pairing can never be written apart (memory.md section 1.1).
    private var scopeBinding: Binding<MemoryScopeAssignment> {
        Binding(
            get: { model.selectedScope ?? .global },
            set: { assignment in
                Task { await model.move(to: assignment) }
            }
        )
    }

    private func sectionTitle(_ text: String) -> some View {
        Text(text)
            .font(SottoFont.heading(size: 13))
            .foregroundStyle(SottoColor.amber)
            .sottoHeading()
    }

    private func errorBanner(_ message: String) -> some View {
        HStack(alignment: .top, spacing: 8) {
            Image(systemName: "exclamationmark.triangle.fill")
                .foregroundStyle(SottoColor.peach)
            Text(message)
                .font(SottoFont.body(size: 12))
                .foregroundStyle(SottoColor.mint)
                .fixedSize(horizontal: false, vertical: true)
            Spacer(minLength: 0)
        }
        .padding(.horizontal, 24)
        .padding(.vertical, 10)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(SottoColor.peach.opacity(0.12))
    }

    /// How this memory came to exist, said plainly.
    ///
    /// An unrecognized source is named as one rather than guessed at: the app is a newer
    /// or older build than the orchestrator often enough that inventing "You added this"
    /// for a source it cannot read would be a lie about provenance.
    static func sourceLabel(_ source: MemorySource) -> String {
        switch source {
        case .user: "You added this"
        case .assistant: "Sotto suggested it, you confirmed"
        case .import: "Imported"
        case .unknown: "Added some other way"
        }
    }

    /// Whether this memory is scoped to a project that no longer exists.
    ///
    /// Such a row is reachable: the project delete cascade is not atomic across the chat
    /// and memory stores (`docs/specs/data-and-rest.md` section 4.12), so a fault partway
    /// through the sweep leaves survivors. They are invisible to recall (nothing resolves
    /// their project) and this pane is the documented place to forget them, so the detail
    /// says so out loud rather than showing a scope that looks fine.
    ///
    /// - Parameters:
    ///   - memory: The memory to check.
    ///   - projectName: Resolves a project id to its name, or nil when unknown.
    /// - Returns: Whether the memory names a project this build cannot resolve.
    static func isOrphaned(_ memory: Memory, projectName: (String) -> String?) -> Bool {
        guard memory.scope == .project, let projectID = memory.projectID else {
            return false
        }
        return projectName(projectID) == nil
    }

    /// Whether the stored vector is missing or stale, so recall cannot rely on this row.
    ///
    /// An empty `embedding_model` is the contract's way of saying a re-embed is pending
    /// (memory.md section 1.3), and the difference is user-visible: an unembedded memory
    /// is stored but effectively unrecallable, which is worth saying out loud.
    static func isAwaitingReembed(_ memory: Memory) -> Bool {
        memory.embeddingModel.isEmpty
    }

    /// One Unix timestamp as a local date and time, or nil when there is none.
    static func timestampLabel(_ timestamp: Double?) -> String? {
        guard let timestamp, timestamp > 0 else {
            return nil
        }
        return dateFormatter.string(from: Date(timeIntervalSince1970: timestamp))
    }
}

/// Shared by every row and fact in the pane; building one per render is measurable.
private let dateFormatter: DateFormatter = {
    let formatter = DateFormatter()
    formatter.dateStyle = .medium
    formatter.timeStyle = .short
    return formatter
}()
