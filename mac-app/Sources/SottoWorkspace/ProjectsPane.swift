// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import OrchestratorClient
import SottoDesign
import SwiftUI

/// The Projects section of the workspace: the project list on the left, and on the right
/// the open project's instructions, its per-project tool overrides, and its chats.
///
/// All the behavior lives in `ProjectsModel`; this is the rendering plus the small bits of
/// view-local state a list needs (which project a create or rename sheet is editing, and
/// which one a delete confirmation is about).
public struct ProjectsPane: View {
    @ObservedObject private var model: ProjectsModel
    @State private var isCreating = false
    @State private var nameDraft = ""
    @State private var renaming: Project?
    @State private var deleting: Project?

    private let onOpenChat: ((String) -> Void)?

    /// Creates the pane over its model.
    ///
    /// - Parameters:
    ///   - model: The pane's model.
    ///   - onOpenChat: Opens a chat in the Chats section (a note group's title, a row of
    ///     the project's chats), or nil when the workspace has no Chats section.
    public init(model: ProjectsModel, onOpenChat: ((String) -> Void)? = nil) {
        self.model = model
        self.onOpenChat = onOpenChat
    }

    public var body: some View {
        HStack(spacing: 0) {
            projectList
                .frame(width: 260)
                .background(SottoColor.surface0)
            Divider().overlay(SottoColor.slateDim.opacity(0.4))
            detail
                .frame(maxWidth: .infinity)
        }
        .background(SottoColor.surface0)
        .task {
            await model.load()
        }
        .sheet(isPresented: $isCreating) {
            nameSheet(title: "New project", confirm: "Create") { name in
                Task { await model.create(name: name) }
            }
        }
        .sheet(item: $renaming) { project in
            nameSheet(title: "Rename project", confirm: "Rename") { name in
                Task { await model.rename(id: project.id, to: name) }
            }
        }
        .confirmationDialog(
            "Delete this project?",
            isPresented: Binding(get: { deleting != nil }, set: {
                if !$0 {
                    deleting = nil
                }
            }),
            presenting: deleting
        ) { project in
            Button("Delete", role: .destructive) {
                deleting = nil
                Task { await model.delete(id: project.id) }
            }
            Button("Cancel", role: .cancel) { deleting = nil }
        } message: { project in
            // The cascade is spelled out, not softened: data-and-rest.md 4.12 deletes
            // the chats, their messages, the project's notes, and its memories along
            // with it, and a confirmation that hid that would be the last chance to say so.
            Text(
                "\"\(project.name)\" is removed, along with its chats and their messages, "
                    + "its notes, its tool overrides, and everything Sotto remembered for it."
            )
        }
    }

    // MARK: - The list

    private var projectList: some View {
        VStack(spacing: 0) {
            Button {
                nameDraft = ""
                isCreating = true
            } label: {
                Label("New project", systemImage: "folder.badge.plus")
                    .font(SottoFont.body(size: 12, weight: .semibold))
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            .foregroundStyle(SottoColor.amber)
            .padding(.horizontal, 16)
            .padding(.vertical, 12)

            Divider().overlay(SottoColor.slateDim.opacity(0.4))

            if model.projects.isEmpty {
                emptyList
            } else {
                ScrollView {
                    VStack(spacing: 2) {
                        ForEach(model.projects) { project in
                            row(project)
                        }
                    }
                    .padding(8)
                }
            }
        }
    }

    private var emptyList: some View {
        VStack(spacing: 8) {
            Text("No projects yet")
                .font(SottoFont.body(size: 12))
                .foregroundStyle(SottoColor.slate)
            Text("A project gives a group of chats their own instructions and tool rules.")
                .font(SottoFont.body(size: 11))
                .foregroundStyle(SottoColor.slateDim)
                .multilineTextAlignment(.center)
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity)
        .padding(.horizontal, 16)
    }

    private func row(_ project: Project) -> some View {
        let isSelected = model.selection == project.id
        return Button {
            Task { await model.select(project.id) }
        } label: {
            ProjectListRow(project: project, isSelected: isSelected)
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
            Button("Rename") {
                nameDraft = project.name
                renaming = project
            }
            Button("Delete", role: .destructive) {
                deleting = project
            }
        }
    }

    private func nameSheet(
        title: String,
        confirm: String,
        run: @escaping (String) -> Void
    ) -> some View {
        VStack(alignment: .leading, spacing: 14) {
            Text(title)
                .font(SottoFont.heading(size: 16))
                .foregroundStyle(SottoColor.mint)
                .sottoHeading()
            TextField("Name", text: $nameDraft)
                .textFieldStyle(.roundedBorder)
                .font(SottoFont.body(size: 13))
            HStack {
                Spacer()
                Button("Cancel") { dismissSheets() }
                Button(confirm) {
                    let name = nameDraft
                    dismissSheets()
                    run(name)
                }
                .buttonStyle(.borderedProminent)
                .tint(SottoColor.amber)
                .disabled(nameDraft.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
            }
        }
        .padding(20)
        .frame(width: 360)
        .background(SottoColor.surface0)
        .preferredColorScheme(.dark)
    }

    private func dismissSheets() {
        isCreating = false
        renaming = nil
    }

    // MARK: - The detail

    private var detail: some View {
        ProjectDetailView(
            model: model,
            onRename: { project in
                nameDraft = project.name
                renaming = project
            },
            onDelete: { project in
                deleting = project
            },
            onOpenChat: onOpenChat
        )
    }
}

#Preview {
    ProjectsPane(model: ProjectsModel(service: PreviewProjectsService()))
        .frame(width: 900, height: 620)
        .preferredColorScheme(.dark)
}

/// A canned `ProjectsService` so the pane previews with no orchestrator.
private struct PreviewProjectsService: ProjectsService {
    func projects() async throws -> [Project] {
        [
            Project(
                id: "p1",
                name: "Launch",
                instructions: "Be concise. Default to checklists.",
                toolOverrides: ["send_sms": true],
                createdAt: 1_751_049_605
            ),
            Project(id: "p2", name: "Home", instructions: nil, toolOverrides: [:], createdAt: 1_750_049_605),
        ]
    }

    func chats(projectID: String) async throws -> [Chat] {
        [Chat(id: "c1", projectID: projectID, title: "Launch checklist", createdAt: 1_751_049_605, shared: true)]
    }

    func globalToolPolicy() async throws -> [ToolPolicyEntry] {
        [ToolPolicyEntry(name: "send_sms", executor: "phone", row: .init(enabled: true), effective: true)]
    }

    func tools() async throws -> [ToolCatalogEntry] {
        [
            ToolCatalogEntry(
                name: "send_sms",
                displayName: "Send SMS",
                description: "Send a text message to a phone number or known contact.",
                risk: .high,
                executor: "phone",
                backedBy: "android.permission.SEND_SMS",
                capability: "sms"
            ),
            ToolCatalogEntry(
                name: "set_timer",
                displayName: "Set a timer",
                description: "Start a countdown timer on the phone.",
                risk: .low,
                executor: "phone",
                backedBy: "android.intent.action.SET_TIMER",
                capability: "timer"
            ),
        ]
    }

    func createProject(name: String) async throws -> Project {
        Project(id: "new", name: name, instructions: nil, toolOverrides: [:], createdAt: 0)
    }

    func updateProject(id: String, edit _: ProjectEdit) async throws -> Project {
        Project(id: id, name: "Launch", instructions: nil, toolOverrides: [:], createdAt: 0)
    }

    func deleteProject(id _: String) async throws {}

    func notes(projectID: String) async throws -> NotesView {
        NotesView(
            notes: [
                ProjectNote(
                    id: "n1",
                    projectID: projectID,
                    chatID: "c1",
                    chatTitle: "Launch checklist",
                    content: "The launch moved to June.",
                    createdAt: 1_751_049_700
                ),
            ],
            tokensUsed: 12,
            tokenCap: 600
        )
    }

    func editNote(id: String, content: String) async throws -> ProjectNote {
        ProjectNote(id: id, projectID: "p1", chatID: "c1", chatTitle: nil, content: content, createdAt: 0)
    }

    func deleteNote(id _: String) async throws {}
}
