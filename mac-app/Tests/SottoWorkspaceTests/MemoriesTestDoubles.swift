// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import Foundation
import OrchestratorClient
@testable import SottoWorkspace

// Test doubles for the Memory surface. Internal, like the Chats and Projects doubles, so
// any file in this target can use them.

/// A scripted `MemoriesService`: the whole Memory surface with no orchestrator.
///
/// `@unchecked Sendable` with no lock, like `FakeProjectsService`: every call comes from
/// `MemoriesModel`, which is main-actor isolated, so the accesses are serialized.
final class FakeMemoriesService: MemoriesService, @unchecked Sendable {
    /// The stored corpus the fake filters and mutates, newest-updated first.
    var stored: [Memory] = []
    /// What `projects()` answers.
    var projects: [Project] = []
    /// Fails the next `memories(filter:)` call.
    var memoriesFailure: Error?
    /// Fails the next `projects()` call.
    var projectsFailure: Error?
    /// Fails the next `createMemory` call.
    var createFailure: Error?
    /// Fails the next `updateMemory` call.
    var updateFailure: Error?
    /// Fails the next `deleteMemory` call.
    var deleteFailure: Error?
    /// When true `memories(filter:)` parks until `releaseListing()` is called, so a test
    /// can act while a listing is still in flight.
    var parksListing = false
    /// When true `updateMemory` parks until `releaseUpdate()` is called, so a test can
    /// type into the editor while a save is still in flight.
    var parksUpdate = false

    // The gates are sticky: a release that arrives before the call has parked is
    // remembered rather than lost. A caller suspends on the way into an `async` seam, so
    // "the task has started" does not mean "the fake has parked", and a plain
    // continuation handoff deadlocks whenever the release wins that race.
    private var listingGate: CheckedContinuation<Void, Never>?
    private var listingReleased = false
    private var updateGate: CheckedContinuation<Void, Never>?
    private var updateReleased = false
    private var nextID = 0

    private(set) var listedFilters: [MemoryFilter] = []
    private(set) var projectsCalls = 0
    private(set) var created: [(content: String, scope: MemoryScopeAssignment)] = []
    private(set) var edits: [(id: String, edit: MemoryEdit)] = []
    private(set) var deleted: [String] = []

    func memories(filter: MemoryFilter) async throws -> [Memory] {
        listedFilters.append(filter)
        if parksListing, !listingReleased {
            await withCheckedContinuation { listingGate = $0 }
        }
        if let memoriesFailure {
            throw memoriesFailure
        }
        return stored.filter { memory in
            switch filter {
            case .all: true
            case .global: memory.scope == .global
            case let .project(id): memory.scope == .project && memory.projectID == id
            }
        }
    }

    /// Lets a parked (or about to park) `memories(filter:)` call finish.
    func releaseListing() {
        listingReleased = true
        listingGate?.resume()
        listingGate = nil
    }

    /// Lets a parked (or about to park) `updateMemory` call finish.
    func releaseUpdate() {
        updateReleased = true
        updateGate?.resume()
        updateGate = nil
    }

    func projects() async throws -> [Project] {
        projectsCalls += 1
        if let projectsFailure {
            throw projectsFailure
        }
        return projects
    }

    func createMemory(content: String, scope: MemoryScopeAssignment) async throws -> Memory {
        created.append((content: content, scope: scope))
        if let createFailure {
            throw createFailure
        }
        nextID += 1
        let memory = makeMemory(
            "new-\(nextID)",
            content: content,
            scope: scope == .global ? .global : .project,
            projectID: scope.projectIDForTest,
            updatedAt: Double(1000 + nextID)
        )
        stored.insert(memory, at: 0)
        return memory
    }

    func updateMemory(id: String, edit: MemoryEdit) async throws -> Memory {
        edits.append((id: id, edit: edit))
        if parksUpdate, !updateReleased {
            await withCheckedContinuation { updateGate = $0 }
        }
        if let updateFailure {
            throw updateFailure
        }
        guard let index = stored.firstIndex(where: { $0.id == id }) else {
            throw FakeMemoriesFailure.missing
        }
        let current = stored[index]
        let updated = Memory(
            id: current.id,
            scope: edit.scope.map { $0 == .global ? .global : .project } ?? current.scope,
            projectID: edit.scope.map(\.projectIDForTest) ?? current.projectID,
            content: edit.content ?? current.content,
            source: current.source,
            embeddingModel: current.embeddingModel,
            createdAt: current.createdAt,
            updatedAt: current.updatedAt + 1,
            lastUsedAt: current.lastUsedAt,
            useCount: current.useCount,
            pinned: edit.pinned ?? current.pinned
        )
        stored[index] = updated
        return updated
    }

    func deleteMemory(id: String) async throws {
        deleted.append(id)
        if let deleteFailure {
            throw deleteFailure
        }
        stored.removeAll { $0.id == id }
    }
}

/// A failure a fake can be scripted with, distinct from `OrchestratorError` so a test
/// can tell "the seam failed" from "the contract failed".
enum FakeMemoriesFailure: Error, Equatable {
    case boom
    case missing
}

extension MemoryScopeAssignment {
    /// The project this assignment names, for a double reconstructing a stored row.
    var projectIDForTest: String? {
        switch self {
        case .global: nil
        case let .project(id): id
        }
    }
}

/// Builds a memory value for a test or a preview.
func makeMemory(
    _ id: String,
    content: String = "Prefers metric units.",
    scope: MemoryScope = .global,
    projectID: String? = nil,
    source: MemorySource = .user,
    updatedAt: Double = 0,
    lastUsedAt: Double? = nil,
    useCount: Int = 0,
    pinned: Bool = false
) -> Memory {
    Memory(
        id: id,
        scope: scope,
        projectID: projectID,
        content: content,
        source: source,
        embeddingModel: "embeddinggemma:300m@1",
        createdAt: updatedAt,
        updatedAt: updatedAt,
        lastUsedAt: lastUsedAt,
        useCount: useCount,
        pinned: pinned
    )
}
