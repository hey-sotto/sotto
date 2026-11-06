// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import OrchestratorClient
import SottoDesign
import SwiftUI

/// The Memory section of the workspace: everything the brain has remembered across
/// chats, on the left, and what the open one says and who can recall it, on the right.
///
/// All the behavior lives in `MemoriesModel`; this is the rendering plus the small bits
/// of view-local state a list needs (the add sheet's draft, and which memory a forget
/// confirmation is about).
public struct MemoriesPane: View {
    @ObservedObject private var model: MemoriesModel
    @State private var isAdding = false
    @State private var contentDraft = ""
    @State private var scopeDraft: MemoryScopeAssignment = .global
    @State private var forgetting: Memory?

    /// Creates the pane over its model.
    public init(model: MemoriesModel) {
        self.model = model
    }

    public var body: some View {
        HStack(spacing: 0) {
            memoryList
                .frame(width: 300)
                .background(SottoColor.surface0)
            Divider().overlay(SottoColor.slateDim.opacity(0.4))
            MemoryDetailView(model: model) { memory in
                forgetting = memory
            }
            .frame(maxWidth: .infinity)
        }
        .background(SottoColor.surface0)
        .task {
            await model.load()
        }
        .sheet(isPresented: $isAdding) {
            addSheet
        }
        .confirmationDialog(
            "Forget this memory?",
            isPresented: Binding(get: { forgetting != nil }, set: {
                if !$0 {
                    forgetting = nil
                }
            }),
            presenting: forgetting
        ) { memory in
            Button("Forget", role: .destructive) {
                forgetting = nil
                Task { await model.forget(id: memory.id) }
            }
            Button("Cancel", role: .cancel) { forgetting = nil }
        } message: { _ in
            // Said plainly because it is true: memory.md section 3.6 makes this an
            // immediate hard delete of the row and its vector, with no undo behind it.
            Text("Sotto forgets it immediately, and there is no undo.")
        }
    }

    // MARK: - The list

    private var memoryList: some View {
        VStack(spacing: 0) {
            Button {
                contentDraft = ""
                scopeDraft = model.selectedScope ?? .global
                isAdding = true
            } label: {
                Label("Remember something", systemImage: "plus.circle")
                    .font(SottoFont.body(size: 12, weight: .semibold))
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            .foregroundStyle(SottoColor.amber)
            .padding(.horizontal, 16)
            .padding(.vertical, 12)

            scopeFilter
                .padding(.horizontal, 12)
                .padding(.bottom, 10)

            Divider().overlay(SottoColor.slateDim.opacity(0.4))

            if model.memories.isEmpty {
                emptyList
            } else {
                ScrollView {
                    VStack(spacing: 2) {
                        ForEach(model.memories) { memory in
                            row(memory)
                        }
                    }
                    .padding(8)
                }
            }
        }
    }

    /// The scope filter. Narrowing is pushed to the endpoint, not applied here, so the
    /// pane reads the contract's own scope filter rather than a local imitation of it.
    private var scopeFilter: some View {
        Picker("Show", selection: filterBinding) {
            Text("All").tag(MemoryFilter.all)
            Text("Everywhere").tag(MemoryFilter.global)
            ForEach(model.scopeProjects) { project in
                Text(project.name).tag(MemoryFilter.project(project.id))
            }
        }
        .labelsHidden()
        .pickerStyle(.menu)
        .tint(SottoColor.amber)
    }

    private var filterBinding: Binding<MemoryFilter> {
        Binding(
            get: { model.filter },
            set: { filter in
                Task { await model.setFilter(filter) }
            }
        )
    }

    private var emptyList: some View {
        VStack(spacing: 8) {
            Text(model.filter == .all ? "Nothing remembered yet" : "Nothing in this scope")
                .font(SottoFont.body(size: 12))
                .foregroundStyle(SottoColor.slate)
            Text("A memory is one durable fact Sotto may recall in a later, unrelated chat.")
                .font(SottoFont.body(size: 11))
                .foregroundStyle(SottoColor.slateDim)
                .multilineTextAlignment(.center)
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity)
        .padding(.horizontal, 16)
    }

    private func row(_ memory: Memory) -> some View {
        let isSelected = model.selection == memory.id
        return Button {
            Task { await model.select(memory.id) }
        } label: {
            MemoryListRow(memory: memory, isSelected: isSelected) { model.projectName(for: $0) }
                .padding(.horizontal, 10)
                .padding(.vertical, 6)
                .frame(maxWidth: .infinity, alignment: .leading)
                .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .background(
            RoundedRectangle(cornerRadius: 7, style: .continuous)
                .fill(isSelected ? SottoColor.amber.opacity(0.3) : Color.clear)
        )
        .accessibilityAddTraits(isSelected ? [.isSelected] : [])
        .contextMenu {
            Button(memory.pinned ? "Unpin" : "Pin") {
                Task {
                    await model.select(memory.id)
                    await model.setPinned(!memory.pinned)
                }
            }
            Button("Forget", role: .destructive) {
                forgetting = memory
            }
        }
    }

    // MARK: - Adding

    private var addSheet: some View {
        VStack(alignment: .leading, spacing: 14) {
            Text("Remember something")
                .font(SottoFont.heading(size: 16))
                .foregroundStyle(SottoColor.mint)
                .sottoHeading()
            Text("One durable fact, in plain prose. Sotto may recall it in any later chat the scope allows.")
                .font(SottoFont.body(size: 11))
                .foregroundStyle(SottoColor.slate)
            TextEditor(text: $contentDraft)
                .font(SottoFont.body(size: 12))
                .foregroundStyle(SottoColor.mint)
                .scrollContentBackground(.hidden)
                .frame(height: 90)
                .padding(8)
                .background(
                    RoundedRectangle(cornerRadius: 7, style: .continuous)
                        .fill(SottoColor.surface1)
                )
            Picker("Who can recall it", selection: $scopeDraft) {
                Text("Everywhere").tag(MemoryScopeAssignment.global)
                ForEach(model.scopeProjects) { project in
                    Text(project.name).tag(MemoryScopeAssignment.project(project.id))
                }
            }
            .pickerStyle(.menu)
            .tint(SottoColor.amber)
            HStack {
                Spacer()
                Button("Cancel") { isAdding = false }
                Button("Remember") {
                    let content = contentDraft
                    let scope = scopeDraft
                    isAdding = false
                    Task { await model.add(content: content, scope: scope) }
                }
                .buttonStyle(.borderedProminent)
                .tint(SottoColor.amber)
                .disabled(contentDraft.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
            }
        }
        .padding(20)
        .frame(width: 420)
        .background(SottoColor.surface0)
        .preferredColorScheme(.dark)
    }
}

#Preview {
    MemoriesPane(model: MemoriesModel(service: PreviewMemoriesService()))
        .frame(width: 900, height: 620)
        .preferredColorScheme(.dark)
}

/// A canned `MemoriesService` so the pane previews with no orchestrator.
private struct PreviewMemoriesService: MemoriesService {
    func memories(filter _: MemoryFilter) async throws -> [Memory] {
        [
            Memory(
                id: "m1",
                scope: .global,
                projectID: nil,
                content: "Prefers metric units and 24-hour time.",
                source: .assistant,
                embeddingModel: "embeddinggemma:300m@1",
                createdAt: 1_751_049_605,
                updatedAt: 1_751_049_605,
                lastUsedAt: 1_752_049_605,
                useCount: 4
            ),
            Memory(
                id: "m2",
                scope: .project,
                projectID: "p1",
                content: "Deploy window for the Launch project is Tuesdays after 6pm.",
                source: .user,
                embeddingModel: "embeddinggemma:300m@1",
                createdAt: 1_750_049_605,
                updatedAt: 1_750_049_605,
                pinned: true
            ),
        ]
    }

    func projects() async throws -> [Project] {
        [Project(id: "p1", name: "Launch", instructions: nil, toolOverrides: [:], createdAt: 1_751_049_605)]
    }

    func createMemory(content: String, scope: MemoryScopeAssignment) async throws -> Memory {
        // Scope and project move together, the way the contract couples them: a preview
        // that answered `project` with a nil project would model the one pairing
        // `MemoryScopeAssignment` exists to make unrepresentable.
        switch scope {
        case .global:
            Memory(id: "new", scope: .global, projectID: nil, content: content)
        case let .project(projectID):
            Memory(id: "new", scope: .project, projectID: projectID, content: content)
        }
    }

    func updateMemory(id: String, edit _: MemoryEdit) async throws -> Memory {
        Memory(id: id, scope: .global, projectID: nil, content: "Prefers metric units.")
    }

    func deleteMemory(id _: String) async throws {}
}
