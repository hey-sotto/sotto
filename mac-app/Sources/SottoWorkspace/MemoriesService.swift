// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import Foundation
import OrchestratorClient

/// Everything the Memory surface needs from the orchestrator data plane.
///
/// A protocol rather than the client itself so `MemoriesModel` is driven by an in-memory
/// double in the unit gate: listing, scoping, editing, and forgetting are all exercised
/// with no orchestrator, no sidecar, and no network.
///
/// The projects read is here rather than borrowed from `ProjectsService` because the two
/// surfaces need different things from it: Projects needs the whole editable project, the
/// Memory pane needs only the names that a scope picker offers and a row labels itself
/// with. Sharing one protocol would drag the tool catalog and the project mutations into
/// a surface that has no business with either.
public protocol MemoriesService: Sendable {
    /// Every stored memory matching one filter (`docs/specs/memory.md` section 7).
    func memories(filter: MemoryFilter) async throws -> [Memory]

    /// Every project, so a scope can be picked and named (data-and-rest.md 4.2).
    func projects() async throws -> [Project]

    /// Stores a new memory (memory.md section 7).
    func createMemory(content: String, scope: MemoryScopeAssignment) async throws -> Memory

    /// Edits a stored memory in place (memory.md section 7).
    func updateMemory(id: String, edit: MemoryEdit) async throws -> Memory

    /// Forgets a memory: an immediate hard delete (memory.md sections 3.6, 7).
    func deleteMemory(id: String) async throws
}

/// `MemoriesService` over the live data-plane client.
///
/// The memory listing needs no cursor draining: `GET /v1/memories` answers a flat
/// `{"data": [...]}` envelope by contract (memory.md section 7). The projects listing is
/// paginated, so that one is drained on the same terms as the Projects pane.
public struct OrchestratorMemoriesService: MemoriesService {
    /// Items requested per page of the projects listing. The ceiling is 200.
    public static let pageSize = 200

    /// The most pages the projects listing follows before it stops.
    public static let maxPages = 25

    private let client: OrchestratorClient

    /// Creates the adapter over a data-plane client.
    public init(client: OrchestratorClient) {
        self.client = client
    }

    public func memories(filter: MemoryFilter) async throws -> [Memory] {
        try await client.listMemories(filter: filter)
    }

    public func projects() async throws -> [Project] {
        var items: [Project] = []
        var cursor: String?
        for _ in 0 ..< Self.maxPages {
            let page = try await client.listProjects(limit: Self.pageSize, cursor: cursor)
            items.append(contentsOf: page.items)
            guard let next = page.nextCursor else {
                return items
            }
            cursor = next
        }
        return items
    }

    public func createMemory(content: String, scope: MemoryScopeAssignment) async throws -> Memory {
        try await client.createMemory(content: content, scope: scope)
    }

    public func updateMemory(id: String, edit: MemoryEdit) async throws -> Memory {
        try await client.updateMemory(id: id, edit: edit)
    }

    public func deleteMemory(id: String) async throws {
        try await client.deleteMemory(id: id)
    }
}
