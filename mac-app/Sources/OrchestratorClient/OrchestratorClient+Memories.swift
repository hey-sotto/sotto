// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import Foundation

/// The memory management surface (`docs/specs/memory.md` section 7): what the brain has
/// remembered across chats, and the calls that inspect, edit, and forget it.
///
/// Split from the projects/chats REST extension because it is a different contract with
/// a different shape: the listing is a flat `{"data": [...]}` envelope rather than a
/// cursor page, and every write is scope-coupled.
public extension OrchestratorClient {
    /// Lists stored memories, optionally narrowed to one scope (memory.md section 7).
    ///
    /// Unpaginated by contract: the corpus is user-sized and capped per scope by
    /// retention, so the whole listing comes back in one call.
    ///
    /// - Parameter filter: Which memories to cover. Defaults to all of them.
    func listMemories(filter: MemoryFilter = .all) async throws -> [Memory] {
        let response: MemoryListResponse = try await get(
            path: apiPath("/memories"),
            query: filter.queryItems
        )
        return response.data
    }

    /// Stores a new memory (memory.md section 7).
    ///
    /// The server computes the embedding; this never sends one, which is what keeps the
    /// documented `embedding_not_accepted` 422 unreachable from this client.
    ///
    /// - Parameters:
    ///   - content: The memory text, plain prose, 1 to 2000 characters.
    ///   - scope: Where the memory is visible, with its project when it has one.
    ///   - source: How it came to exist. Defaults to an explicit human entry; a
    ///     confirmed model proposal is written back as `.assistant`.
    func createMemory(
        content: String,
        scope: MemoryScopeAssignment,
        source: MemorySource = .user
    ) async throws -> Memory {
        try await send(
            method: "POST",
            path: apiPath("/memories"),
            body: MemoryCreateBody(content: content, scope: scope, source: wireSource(source))
        )
    }

    /// Fetches one memory (memory.md section 7).
    func memory(id: String) async throws -> Memory {
        try await get(path: apiPath("/memories/\(escapePathComponent(id))"))
    }

    /// Edits a memory in place (memory.md section 7).
    ///
    /// Only the fields the edit names change. Editing the content re-embeds server-side
    /// and bumps `updated_at`; moving the scope carries the coupled project with it.
    func updateMemory(id: String, edit: MemoryEdit) async throws -> Memory {
        try await send(
            method: "PATCH",
            path: apiPath("/memories/\(escapePathComponent(id))"),
            body: MemoryUpdateBody(edit: edit)
        )
    }

    /// Forgets a memory: an immediate hard delete of the row and its vector (3.6, 7).
    ///
    /// There is no soft-delete window on this path and nothing to undo it with, which is
    /// why the surface driving it confirms first.
    func deleteMemory(id: String) async throws {
        let request = try await makeRequest(
            method: "DELETE",
            path: apiPath("/memories/\(escapePathComponent(id))")
        )
        let response = try await transport.send(request)
        guard (200 ..< 300).contains(response.status) else {
            throw OrchestratorError.fromResponse(status: response.status, body: response.body)
        }
    }

    /// The `source` literal to send for a write.
    ///
    /// `unknown` is a decoding fallback, not a value the contract accepts, so a write
    /// carrying one is sent as `user`: the human is the one issuing the call, and
    /// echoing a literal the server would 422 on helps nobody.
    private nonisolated func wireSource(_ source: MemorySource) -> String {
        source == .unknown ? MemorySource.user.rawValue : source.rawValue
    }
}
