// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import Foundation
import OrchestratorClient
@testable import SottoWorkspace

// Test doubles for the Projects surface. Internal, like the Chats doubles, so any file
// in this target can use them.

/// A scripted `ProjectsService`: the whole Projects surface with no orchestrator.
///
/// `@unchecked Sendable` with no lock, like `FakeChatsService`: every call comes from
/// `ProjectsModel`, which is main-actor isolated, so the accesses are serialized.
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

    private var chatsGate: CheckedContinuation<Void, Never>?
    private var nextID = 0

    private(set) var projectsCalls = 0
    private(set) var toolsCalls = 0
    private(set) var chatRequests: [String] = []
    private(set) var created: [String] = []
    private(set) var edits: [(id: String, edit: ProjectEdit)] = []
    private(set) var deleted: [String] = []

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
        chatRequests.append(projectID)
        if parksChats {
            await withCheckedContinuation { chatsGate = $0 }
        }
        if let chatsFailure {
            throw chatsFailure
        }
        return chats[projectID] ?? []
    }

    /// Lets a parked `chats(projectID:)` call finish.
    func releaseChats() {
        chatsGate?.resume()
        chatsGate = nil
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
            createdAt: current.createdAt
        )
        projects[index] = updated
        return updated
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
    createdAt: Double = 0
) -> Project {
    Project(
        id: id,
        name: name,
        instructions: instructions,
        toolOverrides: toolOverrides,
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
