// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import Foundation
import OrchestratorClient
@testable import SottoWorkspace

// Test doubles for the Projects surface. Internal, like the Chats doubles, so any file
// in this target can use them.

/// A scripted `ProjectsService`: the whole Projects surface with no orchestrator.
///
/// `@unchecked Sendable`. `ProjectsModel` reads a project's chats and its notes together,
/// so those two calls (and the fields they touch) go through `lock`; every other call
/// comes from `ProjectsModel` one at a time, so its accesses are serialized by the main
/// actor.
final class FakeProjectsService: ProjectsService, @unchecked Sendable {
    /// What `projects()` answers, newest first.
    var projects: [Project] = []
    /// What `chats(projectID:)` answers, by project id.
    var chats: [String: [Chat]] = [:]
    /// What `tools()` answers.
    var tools: [ToolCatalogEntry] = []
    /// What `globalToolPolicy()` answers.
    var globalPolicy: [ToolPolicyEntry] = []
    /// Fails the next `globalToolPolicy()` call.
    var globalPolicyFailure: Error?
    /// Fails the next `projects()` call.
    var projectsFailure: Error?
    /// Fails the next `chats(projectID:)` call.
    var chatsFailure: Error?
    /// Fails the next `tools()` call.
    var toolsFailure: Error?
    /// Fails the next `createProject` call.
    var createFailure: Error?
    /// Fails the next `updateProject` call.
    var updateFailure: Error?
    /// Fails the next `deleteProject` call.
    var deleteFailure: Error?
    /// When true `chats(projectID:)` parks until `releaseChats()` is called, so a test
    /// can act while a project's chat list is still loading.
    var parksChats = false

    /// What `notes(projectID:)` answers, by project id.
    var notes: [String: NotesView] = [:]
    /// Fails the next `notes(projectID:)` call.
    var notesFailure: Error?
    /// Fails the next `editNote` call.
    var editNoteFailure: Error?
    /// Fails the next `deleteNote` call.
    var deleteNoteFailure: Error?

    /// When true `chats(projectID:)` does not answer until `notes(projectID:)` has been
    /// called, so a test can tell an open that reads both together from one that reads
    /// them in turn.
    var chatsWaitForNotes = false
    /// Whether `notes(projectID:)` had started by the time a waiting `chats(projectID:)`
    /// answered.
    private(set) var notesStartedBeforeChatsAnswered = false

    private var chatsGate: CheckedContinuation<Void, Never>?
    private var notesGate: CheckedContinuation<Void, Never>?
    private var nextID = 0
    private let lock = NSLock()
    private var chatRequestList: [String] = []
    private var notesRequestList: [String] = []

    private(set) var projectsCalls = 0
    private(set) var toolsCalls = 0
    var chatRequests: [String] {
        lock.withLock { chatRequestList }
    }

    private(set) var created: [String] = []
    private(set) var edits: [(id: String, edit: ProjectEdit)] = []
    private(set) var deleted: [String] = []
    var notesRequests: [String] {
        lock.withLock { notesRequestList }
    }

    private(set) var noteEdits: [(id: String, content: String)] = []
    private(set) var deletedNotes: [String] = []

    func projects() async throws -> [Project] {
        projectsCalls += 1
        if let projectsFailure {
            throw projectsFailure
        }
        return projects
    }

    func tools() async throws -> [ToolCatalogEntry] {
        toolsCalls += 1
        if let toolsFailure {
            throw toolsFailure
        }
        return tools
    }

    func globalToolPolicy() async throws -> [ToolPolicyEntry] {
        if let globalPolicyFailure {
            throw globalPolicyFailure
        }
        return globalPolicy
    }

    func chats(projectID: String) async throws -> [Chat] {
        lock.withLock { chatRequestList.append(projectID) }
        if chatsWaitForNotes {
            // Waits on a gate that `notes(projectID:)` opens, so the order is observed
            // rather than guessed with a bounded spin. A model that never reads the notes
            // hangs here, which the test runner reports as a failure.
            await withCheckedContinuation { continuation in
                let open = lock.withLock {
                    let seen = !notesRequestList.isEmpty
                    if !seen {
                        notesGate = continuation
                    }
                    return seen
                }
                if open {
                    continuation.resume()
                }
            }
            lock.withLock { notesStartedBeforeChatsAnswered = !notesRequestList.isEmpty }
        }
        if parksChats {
            await withCheckedContinuation { continuation in
                lock.withLock { chatsGate = continuation }
            }
        }
        return try lock.withLock {
            if let chatsFailure {
                throw chatsFailure
            }
            return chats[projectID] ?? []
        }
    }

    /// Lets a parked `chats(projectID:)` call finish.
    func releaseChats() {
        let gate = lock.withLock {
            defer { chatsGate = nil }
            return chatsGate
        }
        gate?.resume()
    }

    func createProject(name: String) async throws -> Project {
        created.append(name)
        if let createFailure {
            throw createFailure
        }
        nextID += 1
        let project = makeProject("new-\(nextID)", name: name, createdAt: Double(100 + nextID))
        projects.insert(project, at: 0)
        return project
    }

    func updateProject(id: String, edit: ProjectEdit) async throws -> Project {
        edits.append((id: id, edit: edit))
        if let updateFailure {
            throw updateFailure
        }
        guard let index = projects.firstIndex(where: { $0.id == id }) else {
            throw FakeProjectsFailure.missing
        }
        let current = projects[index]
        let instructions: String? = switch edit.instructions {
        case .unchanged: current.instructions
        case let .set(value): value
        case .cleared: nil
        }
        let updated = Project(
            id: current.id,
            name: edit.name ?? current.name,
            instructions: instructions,
            toolOverrides: edit.toolOverrides ?? current.toolOverrides,
            createdAt: current.createdAt,
            isDefault: current.isDefault
        )
        projects[index] = updated
        return updated
    }

    func notes(projectID: String) async throws -> NotesView {
        let waiting = lock.withLock {
            notesRequestList.append(projectID)
            let gate = notesGate
            notesGate = nil
            return gate
        }
        waiting?.resume()
        return try lock.withLock {
            if let notesFailure {
                throw notesFailure
            }
            return notes[projectID] ?? NotesView(notes: [], tokensUsed: 0, tokenCap: 600)
        }
    }

    /// Edits a stored note in place and grows the meter, the way the server re-sizes
    /// the block after an edit.
    func editNote(id: String, content: String) async throws -> ProjectNote {
        noteEdits.append((id: id, content: content))
        if let editNoteFailure {
            throw editNoteFailure
        }
        for (projectID, view) in notes {
            guard let index = view.notes.firstIndex(where: { $0.id == id }) else {
                continue
            }
            let current = view.notes[index]
            let edited = ProjectNote(
                id: current.id,
                projectID: current.projectID,
                chatID: current.chatID,
                chatTitle: current.chatTitle,
                content: content,
                createdAt: current.createdAt,
                updatedAt: current.createdAt + 1,
                ownerEdited: true
            )
            var list = view.notes
            list[index] = edited
            notes[projectID] = NotesView(
                notes: list,
                tokensUsed: view.tokensUsed + content.count / 4,
                tokenCap: view.tokenCap
            )
            return edited
        }
        throw FakeProjectsFailure.missing
    }

    func deleteNote(id: String) async throws {
        deletedNotes.append(id)
        if let deleteNoteFailure {
            throw deleteNoteFailure
        }
        for (projectID, view) in notes where view.notes.contains(where: { $0.id == id }) {
            notes[projectID] = NotesView(
                notes: view.notes.filter { $0.id != id },
                tokensUsed: max(0, view.tokensUsed - 10),
                tokenCap: view.tokenCap
            )
        }
    }

    func deleteProject(id: String) async throws {
        deleted.append(id)
        if let deleteFailure {
            throw deleteFailure
        }
        projects.removeAll { $0.id == id }
    }
}

/// A failure a fake can be scripted with, distinct from `OrchestratorError` so a test
/// can tell "the seam failed" from "the contract failed".
enum FakeProjectsFailure: Error, Equatable {
    case boom
    case missing
}

/// Builds a project value for a test or a preview.
func makeProject(
    _ id: String,
    name: String = "Project",
    instructions: String? = nil,
    toolOverrides: [String: Bool] = [:],
    createdAt: Double = 0,
    isDefault: Bool = false
) -> Project {
    Project(
        id: id,
        name: name,
        instructions: instructions,
        toolOverrides: toolOverrides,
        createdAt: createdAt,
        isDefault: isDefault
    )
}

/// Builds a project note for a test or a preview.
func makeNote(
    _ id: String,
    chatID: String?,
    chatTitle: String? = nil,
    content: String = "A note.",
    createdAt: Double = 0,
    projectID: String = "p1"
) -> ProjectNote {
    ProjectNote(
        id: id,
        projectID: projectID,
        chatID: chatID,
        chatTitle: chatTitle,
        content: content,
        createdAt: createdAt
    )
}

/// Builds a tool catalog entry for a test or a preview.
func makeTool(
    _ name: String,
    displayName: String = "Tool",
    risk: ToolRisk = .low,
    executor: String = "phone",
    capability: String? = "cap"
) -> ToolCatalogEntry {
    ToolCatalogEntry(
        name: name,
        displayName: displayName,
        description: "Does a thing.",
        risk: risk,
        executor: executor,
        backedBy: "android.permission.THING",
        capability: capability
    )
}
