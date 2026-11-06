// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import Foundation
import OrchestratorClient
import os

/// How the Chats pane organizes one `hidden=any` read, and the row actions that rename,
/// delete, or change a chat's place in it (`docs/specs/data-and-rest.md` sections 3.2,
/// 4.8, 4.9, and 4.16).
public extension ChatsModel {
    private static let logger = Logger(subsystem: "com.doyled-it.sotto.macapp", category: "chats")

    /// The pinned chats that are not hidden, project chats included, newest first.
    var pinnedChats: [Chat] {
        Self.byActivity(chats.filter { $0.pinned && !$0.hidden })
    }

    /// The chats outside any real project that are neither pinned nor hidden, newest
    /// first. A project's own chats live under the project, not here.
    var recentChats: [Chat] {
        Self.byActivity(chats.filter { !$0.pinned && !$0.hidden && !isInProject($0) })
    }

    /// The hidden voice chats, newest first.
    var voiceChats: [Chat] {
        Self.byActivity(chats.filter(\.hidden))
    }

    /// How many hidden voice chats there are, for the collapsed section's heading.
    var voiceCommandsCount: Int {
        chats.filter(\.hidden).count
    }

    /// The collapsed Voice commands heading.
    nonisolated static func voiceCommandsTitle(count: Int) -> String {
        "Voice commands (\(count))"
    }

    /// The implicit default project, when the brain has one yet.
    var defaultProject: Project? {
        projects.first(where: \.isDefault)
    }

    /// Whether a chat is in a real project, one other than the default.
    ///
    /// Keyed on the known projects rather than on a non-nil `projectID`: before the
    /// list of projects has been read, or for a project created since, a chat stays in
    /// Recents rather than vanishing from the pane.
    func isInProject(_ chat: Chat) -> Bool {
        guard let projectID = chat.projectID else {
            return false
        }
        return projects.contains { $0.id == projectID && !$0.isDefault }
    }

    /// The name of the real project a chat is in, or nil.
    func projectName(for chat: Chat) -> String? {
        guard isInProject(chat) else {
            return nil
        }
        return projects.first { $0.id == chat.projectID }?.name
    }

    /// Whether a chat can be shared: only one in a real project feeds project notes.
    func canShare(_ chat: Chat) -> Bool {
        isInProject(chat)
    }

    /// Whether a chat can be taken out of its project, which names the default project.
    func canMoveOut(_ chat: Chat) -> Bool {
        isInProject(chat) && defaultProject != nil
    }

    /// The real projects a chat can move into: every one but the default and its own.
    func moveTargets(for chat: Chat) -> [Project] {
        projects.filter { !$0.isDefault && $0.id != chat.projectID }
    }

    /// Keeps a hidden voice chat: it moves into the chat list for good.
    func keep(chatID: String) async {
        await update(chatID: chatID, hidden: false)
    }

    /// Keeps a hidden voice chat and pins it, in one write. Pinning a chat that stayed
    /// hidden would show it nowhere, since a hidden chat lives only in Voice commands.
    func keepAndPin(chatID: String) async {
        await update(chatID: chatID, pinned: true, hidden: false)
    }

    /// Pins or unpins a chat.
    func setPinned(chatID: String, _ pinned: Bool) async {
        await update(chatID: chatID, pinned: pinned)
    }

    /// Shares a chat with its project's notes, or makes it private again.
    func setShared(chatID: String, _ shared: Bool) async {
        await update(chatID: chatID, shared: shared)
    }

    /// Moves a chat into a project.
    func move(chatID: String, toProject projectID: String) async {
        await update(chatID: chatID, projectID: projectID)
    }

    /// Takes a chat out of its project by moving it into the default project, which is
    /// what "no project" is on the server. A move never sends a null project.
    ///
    /// The default project may have been created since the projects were last read (the
    /// first turn that names no project creates it), so a missing one is read again
    /// before giving up.
    func moveOutOfProject(chatID: String) async {
        if defaultProject == nil {
            await refreshProjects(quietly: true)
        }
        guard let defaultID = defaultProject?.id else {
            errorMessage = "The brain has no default project yet, so this chat cannot leave its project."
            return
        }
        await move(chatID: chatID, toProject: defaultID)
    }

    /// Whether any section has a chat to show. A store holding only unpinned project
    /// chats lists nothing here, so the pane shows its empty state.
    var hasListedChats: Bool {
        !pinnedChats.isEmpty || !recentChats.isEmpty || voiceCommandsCount > 0
    }

    /// Asks for a chat to be opened from another section (a project's note group,
    /// say). The Chats pane's own `load`, which runs when the section opens, opens it, so
    /// one request is one transcript read and one warm.
    func requestReveal(chatID: String) {
        pendingReveal = chatID
    }

    /// Opens a chat from another section and loads the list around it.
    ///
    /// The list is read before the chat is selected, so the chat's project is known and
    /// the next turn names it, and `load` never replaces it with the newest one.
    func reveal(chatID: String) async {
        requestReveal(chatID: chatID)
        await load()
    }

    /// Re-reads the projects that organize the list.
    ///
    /// A failed read keeps the last good list; with none, every chat whose project is
    /// unknown stays in Recents. Quietly means the failure is logged, not shown.
    internal func refreshProjects(quietly: Bool) async {
        do {
            projects = try await service.projects()
        } catch {
            if quietly {
                Self.logger.info("reading projects failed: \(String(describing: error))")
            } else {
                report(error)
            }
        }
    }

    /// The newest chat the list shows (Pinned or Recents), never a hidden one.
    internal var newestListedChat: Chat? {
        Self.byActivity(pinnedChats + recentChats).first
    }

    /// Orders chats by last activity, newest first. Ties keep the order the brain
    /// listed them in, which already breaks them by id (data-and-rest.md section 4.5).
    internal nonisolated static func byActivity(_ chats: [Chat]) -> [Chat] {
        chats.enumerated()
            .sorted { lhs, rhs in
                if lhs.element.lastActivityAt != rhs.element.lastActivityAt {
                    return lhs.element.lastActivityAt > rhs.element.lastActivityAt
                }
                return lhs.offset < rhs.offset
            }
            .map(\.element)
    }

    // MARK: - Managing chats

    /// Deletes a chat, closing it first when it is the open one.
    func delete(chatID: String) async {
        do {
            try await service.deleteChat(id: chatID)
        } catch {
            report(error)
            return
        }
        chats.removeAll { $0.id == chatID }
        if selection == chatID {
            await select(nil)
        }
    }

    /// Renames a chat, or clears its title when the new one is blank.
    ///
    /// Blank collapses to nil rather than being stored: the contract allows a
    /// zero-length title (section 4.8), but an "untitled" chat and one titled with a
    /// space should not be two different states in the list.
    func rename(chatID: String, title: String?) async {
        let trimmed = title?.trimmingCharacters(in: .whitespacesAndNewlines)
        let resolved = (trimmed?.isEmpty ?? true) ? nil : trimmed
        do {
            let updated = try await service.renameChat(id: chatID, title: resolved)
            guard let index = chats.firstIndex(where: { $0.id == chatID }) else {
                return
            }
            chats[index] = updated
        } catch {
            report(error)
        }
    }

    /// Sends one chat update and writes the answer back into the list.
    ///
    /// The open chat follows a move: its next turn names the new project, though the
    /// server would also resolve the chat under its current project and echo it.
    internal func update(
        chatID: String,
        pinned: Bool? = nil,
        hidden: Bool? = nil,
        shared: Bool? = nil,
        projectID: String? = nil
    ) async {
        do {
            let updated = try await service.updateChat(
                id: chatID,
                pinned: pinned,
                hidden: hidden,
                shared: shared,
                projectID: projectID
            )
            if let index = chats.firstIndex(where: { $0.id == chatID }) {
                chats[index] = updated
            }
            if selection == chatID {
                selectedProjectID = updated.projectID
            }
        } catch {
            report(error)
        }
    }

    /// Asks the brain to warm a chat's next prompt, fire and forget.
    ///
    /// A warm only saves time on the first turn, so a failure is logged and never
    /// shown: the turn still works, it is just a cold read.
    internal func warm(_ chatID: String) {
        let service = service
        Task {
            do {
                try await service.warmChat(id: chatID)
            } catch {
                Self.logger.info("warming chat \(chatID, privacy: .public) failed: \(String(describing: error))")
            }
        }
    }
}
