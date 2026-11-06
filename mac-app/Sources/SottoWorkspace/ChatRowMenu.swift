// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import OrchestratorClient
import SwiftUI

/// A chat row's context menu.
///
/// A hidden voice chat offers Keep, Pin, and Delete. Any other chat offers Rename, Pin
/// or Unpin, Move to project, Make shared or Make private (only in a real project), and
/// Delete. Rename and Delete arrive as closures because the sheet and the confirmation
/// they open belong to the pane.
struct ChatRowMenu: View {
    @ObservedObject var model: ChatsModel
    let chat: Chat
    let onRename: () -> Void
    let onDelete: () -> Void

    var body: some View {
        if chat.hidden {
            voiceMenu(chat)
        } else {
            chatMenu(chat)
        }
    }

    /// A hidden voice chat's actions. Pin keeps it too, since a pin on a chat that stays
    /// hidden would show nowhere.
    @ViewBuilder
    private func voiceMenu(_ chat: Chat) -> some View {
        Button("Keep") {
            Task { await model.keep(chatID: chat.id) }
        }
        Button("Pin") {
            Task { await model.keepAndPin(chatID: chat.id) }
        }
        Button("Delete", role: .destructive, action: onDelete)
    }

    @ViewBuilder
    private func chatMenu(_ chat: Chat) -> some View {
        Button("Rename", action: onRename)
        Button(chat.pinned ? "Unpin" : "Pin") {
            Task { await model.setPinned(chatID: chat.id, !chat.pinned) }
        }
        moveMenu(chat)
        if model.canShare(chat) {
            Button(chat.shared ? "Make private" : "Make shared") {
                Task { await model.setShared(chatID: chat.id, !chat.shared) }
            }
        }
        Divider()
        Button("Delete", role: .destructive, action: onDelete)
    }

    @ViewBuilder
    private func moveMenu(_ chat: Chat) -> some View {
        let targets = model.moveTargets(for: chat)
        let canMoveOut = model.canMoveOut(chat)
        if !targets.isEmpty || canMoveOut {
            Menu("Move to project") {
                ForEach(targets) { project in
                    Button(project.name) {
                        Task { await model.move(chatID: chat.id, toProject: project.id) }
                    }
                }
                if canMoveOut {
                    if !targets.isEmpty {
                        Divider()
                    }
                    Button("No project") {
                        Task { await model.moveOutOfProject(chatID: chat.id) }
                    }
                }
            }
        }
    }
}
