// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import Foundation
import OrchestratorClient
import SottoDesign
import SwiftUI

/// The right half of the Projects pane: what the open project actually changes.
///
/// Four sections, in the order they matter: the instructions prepended to every turn,
/// the notes the project's shared chats wrote, the per-project tool overrides, and the
/// chats that inherit all three. Rename and delete arrive as closures because the
/// sheets and the confirmation dialog they drive belong to the pane, which owns the
/// list they also act on.
struct ProjectDetailView: View {
    @ObservedObject var model: ProjectsModel
    let onRename: (Project) -> Void
    let onDelete: (Project) -> Void
    /// Opens one of the project's chats in the Chats section, or nil when there is none.
    var onOpenChat: ((String) -> Void)?

    var body: some View {
        VStack(spacing: 0) {
            if let project = model.selectedProject {
                ScrollView {
                    VStack(alignment: .leading, spacing: 22) {
                        header(project)
                        instructionsSection
                        notesSection
                        overridesSection
                        chatsSection
                    }
                    .padding(24)
                    .frame(maxWidth: .infinity, alignment: .leading)
                }
            } else {
                SectionPlaceholder(
                    systemImage: "folder",
                    title: "No project open",
                    blurb: "Group related chats and give them their own instructions and tool rules."
                )
            }
            if let message = model.errorMessage {
                errorBanner(message)
            }
        }
    }

    /// The word on a project chat's tag.
    static func shareTag(_ chat: Chat) -> String {
        chat.shared ? "Shared" : "Private"
    }

    private func header(_ project: Project) -> some View {
        HStack(alignment: .firstTextBaseline) {
            Text(project.name)
                .font(SottoFont.heading(size: 20))
                .foregroundStyle(SottoColor.mint)
                .sottoHeading()
            Spacer()
            Button("Rename") { onRename(project) }
                .buttonStyle(.plain)
                .font(SottoFont.body(size: 12))
                .foregroundStyle(SottoColor.amber)
            Button("Delete") { onDelete(project) }
                .buttonStyle(.plain)
                .font(SottoFont.body(size: 12))
                .foregroundStyle(SottoColor.peach)
        }
    }

    private var instructionsSection: some View {
        VStack(alignment: .leading, spacing: 8) {
            sectionTitle("Instructions")
            Text("Prepended to every turn in this project.")
                .font(SottoFont.body(size: 11))
                .foregroundStyle(SottoColor.slate)
            TextEditor(text: $model.instructionsDraft)
                .font(SottoFont.body(size: 12))
                .foregroundStyle(SottoColor.mint)
                .scrollContentBackground(.hidden)
                .frame(minHeight: 96)
                .padding(8)
                .background(
                    RoundedRectangle(cornerRadius: 7, style: .continuous)
                        .fill(SottoColor.surface1)
                )
            HStack {
                Spacer()
                // Enabled only on a real change: project instructions steer every turn in
                // the project, so an always-live Save invites writing a half-typed one.
                Button("Save instructions") {
                    Task { await model.saveInstructions() }
                }
                .buttonStyle(.borderedProminent)
                .tint(SottoColor.amber)
                .disabled(!model.hasUnsavedInstructions || model.phase == .saving)
            }
        }
    }

    private var notesSection: some View {
        VStack(alignment: .leading, spacing: 8) {
            sectionTitle("Notes")
            ProjectNotesSection(model: model, onOpenChat: onOpenChat)
        }
    }

    private var overridesSection: some View {
        VStack(alignment: .leading, spacing: 8) {
            sectionTitle("Tool overrides")
            // The loop layers tool_policy narrowest-first (tools.md 4.2), so Default is the
            // account-wide setting, and each Default segment says what that is right now.
            Text("Default follows the account-wide Tools setting in Settings. On and Off override it for this project.")
                .font(SottoFont.body(size: 11))
                .foregroundStyle(SottoColor.slate)
            if let notice = model.toolsNotice {
                Text(notice)
                    .font(SottoFont.body(size: 11))
                    .foregroundStyle(SottoColor.peach)
            }
            if model.tools.isEmpty {
                Text("The tool catalog is not available.")
                    .font(SottoFont.body(size: 12))
                    .foregroundStyle(SottoColor.slateDim)
            } else {
                VStack(spacing: 0) {
                    ForEach(model.tools) { tool in
                        ToolOverrideRow(
                            tool: tool,
                            state: model.overrideState(for: tool.name),
                            options: model.options(for: tool),
                            label: { model.label(for: $0, tool: tool.name) },
                            isBusy: model.phase == .saving,
                            onChange: { state in
                                Task { await model.setOverride(tool: tool.name, to: state) }
                            }
                        )
                        Divider().overlay(SottoColor.slateDim.opacity(0.35))
                    }
                }
            }
        }
    }

    private var chatsSection: some View {
        VStack(alignment: .leading, spacing: 8) {
            sectionTitle("Chats in this project")
            Text("A shared chat feeds the notes above. A private one only reads them.")
                .font(SottoFont.body(size: 11))
                .foregroundStyle(SottoColor.slate)
            if model.chats.isEmpty {
                Text("No chats yet.")
                    .font(SottoFont.body(size: 12))
                    .foregroundStyle(SottoColor.slateDim)
            } else {
                VStack(spacing: 2) {
                    ForEach(model.chats) { chat in
                        chatRow(chat)
                    }
                }
            }
        }
    }

    @ViewBuilder
    private func chatRow(_ chat: Chat) -> some View {
        let row = ChatListRow(chat: chat, isSelected: false, tag: Self.shareTag(chat))
            .padding(.horizontal, 10)
            .padding(.vertical, 5)
            .frame(maxWidth: .infinity, alignment: .leading)
            .contentShape(Rectangle())
        if let onOpenChat {
            Button { onOpenChat(chat.id) } label: { row }
                .buttonStyle(.plain)
                .accessibilityHint("Opens the chat")
        } else {
            row
        }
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
}
