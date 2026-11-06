// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import Foundation
import OrchestratorClient
import os

/// The Chats list's three sections, built from one `hidden=any` read and the known
/// projects (`docs/specs/data-and-rest.md` section 3.2).
///
/// Built once whenever the chats or the projects change, not on every render: the pane
/// redraws on every streamed token, and re-filtering and re-sorting the whole list each
/// time is wasted work that grows with the store.
struct ChatListSections: Equatable {
    /// The pinned chats that are not hidden, project chats included, newest first.
    var pinned: [Chat] = []
    /// The chats outside any shown project that are neither pinned nor hidden, newest first.
    var recents: [Chat] = []
    /// The hidden voice chats, newest first.
    var voice: [Chat] = []

    init() {}

    init(chats: [Chat], projects: [Project]) {
        let shownProjectIDs = Set(projects.filter(\.isShownAsProject).map(\.id))
        for chat in Self.byActivity(chats) {
            if chat.hidden {
                voice.append(chat)
            } else if chat.pinned {
                pinned.append(chat)
            } else if !(chat.projectID.map(shownProjectIDs.contains) ?? false) {
                recents.append(chat)
            }
        }
    }

    /// Orders chats by last activity, newest first. Ties keep the order the brain
    /// listed them in, which already breaks them by id (data-and-rest.md section 4.5).
    static func byActivity(_ chats: [Chat]) -> [Chat] {
        chats.enumerated()
            .sorted { lhs, rhs in
                if lhs.element.lastActivityAt != rhs.element.lastActivityAt {
                    return lhs.element.lastActivityAt > rhs.element.lastActivityAt
                }
                return lhs.offset < rhs.offset
            }
            .map(\.element)
    }
}

/// How the Chats pane organizes one `hidden=any` read, and the row actions that rename,
/// delete, or change a chat's place in it (`docs/specs/data-and-rest.md` sections 3.2,
/// 4.8, 4.9, and 4.16).
public extension ChatsModel {
    private static let logger = Logger(subsystem: "com.doyled-it.sotto.macapp", category: "chats")

    /// The pinned chats that are not hidden, project chats included, newest first.
    var pinnedChats: [Chat] {
        sections.pinned
    }

    /// The chats outside any shown project that are neither pinned nor hidden, newest
    /// first. A project's own chats live under the project, not here; a chat in the
    /// default project, or in a leftover copy of it, is outside any project.
    var recentChats: [Chat] {
        sections.recents
    }

    /// The hidden voice chats, newest first.
    var voiceChats: [Chat] {
        sections.voice
    }

    /// How many hidden voice chats there are, for the collapsed section's heading.
    var voiceCommandsCount: Int {
        sections.voice.count
    }

    /// The collapsed Voice commands heading.
    nonisolated static func voiceCommandsTitle(count: Int) -> String {
        "Voice commands (\(count))"
    }

    /// The implicit default project, when the brain has one yet. Never a leftover copy
    /// of it: a move out of a project names only the real default.
    var defaultProject: Project? {
        projects.first(where: \.isDefault)
    }

    /// Whether a chat is in a project the workspace shows: one other than the default
    /// project and its leftover copies (`Project.isShownAsProject`).
    ///
    /// Keyed on the known projects rather than on a non-nil `projectID`: before the
    /// list of projects has been read, or for a project created since, a chat stays in
    /// Recents rather than vanishing from the pane.
    func isInProject(_ chat: Chat) -> Bool {
        guard let projectID = chat.projectID else {
            return false
        }
        return projects.contains { $0.id == projectID && $0.isShownAsProject }
    }

    /// The name of the shown project a chat is in, or nil.
    func projectName(for chat: Chat) -> String? {
        guard isInProject(chat) else {
            return nil
        }
        return projects.first { $0.id == chat.projectID }?.name
    }

    /// Whether a chat can be shared: only one in a shown project feeds project notes.
    func canShare(_ chat: Chat) -> Bool {
        isInProject(chat)
    }

    /// Whether a chat can be taken out of its project, which names the default project.
    ///
    /// Offered for every chat in a shown project, whether or not the default project is
    /// known yet: the move reads the projects again when it is not.
    func canMoveOut(_ chat: Chat) -> Bool {
        isInProject(chat)
    }

    /// The projects a chat can move into: every shown project but its own.
    func moveTargets(for chat: Chat) -> [Project] {
        projects.filter { $0.isShownAsProject && $0.id != chat.projectID }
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
        if defaultProject == nil, let failure = await refreshProjects() {
            report(failure)
            return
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
        !sections.pinned.isEmpty || !sections.recents.isEmpty || !sections.voice.isEmpty
    }

    /// Asks for a chat to be opened from another section (a project's note group,
    /// say). The Chats pane's own `load`, which runs when the section opens, opens it, so
    /// one request is one transcript read and one warm.
    func requestReveal(chatID: String) {
        pendingReveal = chatID
    }

    /// Re-reads the projects that organize the list.
    ///
    /// A failed read keeps the last good list; with none, every chat whose project is
    /// unknown stays in Recents. The caller decides whether the failure is shown.
    ///
    /// - Returns: The failure, or nil when the read worked.
    internal func refreshProjects() async -> Error? {
        do {
            projects = try await service.projects()
            return nil
        } catch {
            return error
        }
    }

    /// The newest chat the list shows (Pinned or Recents), never a hidden one.
    internal var newestListedChat: Chat? {
        ChatListSections.byActivity(sections.pinned + sections.recents).first
    }

    // MARK: - Managing chats

    /// Deletes a chat, closing it first when it is the open one.
    func delete(chatID: String) async {
        errorMessage = nil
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
        errorMessage = nil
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
        // A banner from an earlier failure is not about this action, so a success must
        // not leave it on screen.
        errorMessage = nil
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
