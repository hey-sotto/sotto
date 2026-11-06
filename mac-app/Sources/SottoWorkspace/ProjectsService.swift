// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import Foundation
import OrchestratorClient

/// Everything the Projects surface needs from the orchestrator data plane.
///
/// A protocol rather than the client itself so `ProjectsModel` is driven by an in-memory
/// double in the unit gate: create, rename, delete, instructions, and per-project tool
/// overrides are all exercised with no orchestrator, no sidecar, and no network.
///
/// The listing calls answer whole collections, not pages: cursor following belongs to
/// the adapter (`docs/specs/data-and-rest.md` section 3.4), not to a view model.
public protocol ProjectsService: Sendable {
    /// Every project, most recent first (data-and-rest.md section 4.2).
    func projects() async throws -> [Project]

    /// The chats that belong to one project, hidden voice chats left out, most recently
    /// active first (data-and-rest.md section 4.5).
    func chats(projectID: String) async throws -> [Chat]

    /// Every registered tool, for the override editor (`docs/specs/tools.md` 4.5).
    func tools() async throws -> [ToolCatalogEntry]

    /// Every tool's stored row and effective enablement at the global scope
    /// (`docs/specs/tools.md` 4.4), which is what an unset project override inherits.
    func globalToolPolicy() async throws -> [ToolPolicyEntry]

    /// Creates a project (data-and-rest.md section 4.1).
    func createProject(name: String) async throws -> Project

    /// Updates a project's mutable fields (data-and-rest.md section 4.11).
    func updateProject(id: String, edit: ProjectEdit) async throws -> Project

    /// Deletes a project and everything in it: its chats, their messages, its notes,
    /// its tool policies, and its memories (data-and-rest.md section 4.12).
    func deleteProject(id: String) async throws

    /// A project's live notes and the size of its notes block (data-and-rest.md 4.13).
    func notes(projectID: String) async throws -> NotesView

    /// Replaces a note's text as the owner (data-and-rest.md section 4.14).
    func editNote(id: String, content: String) async throws -> ProjectNote

    /// Deletes a note (data-and-rest.md section 4.15).
    func deleteNote(id: String) async throws
}

/// `ProjectsService` over the live data-plane client.
///
/// Its one piece of behavior is draining a paginated listing, on the same terms as
/// `OrchestratorChatsService`: follow `next_cursor` until the listing is exhausted or
/// `maxPages` pages have been read. The cap is a backstop against a server that keeps
/// minting cursors, not a feature.
public struct OrchestratorProjectsService: ProjectsService {
    /// Items requested per page. The contract's ceiling is 200 (section 3.4).
    public static let pageSize = 200

    /// The most pages one listing follows before it stops.
    public static let maxPages = 25

    private let client: OrchestratorClient

    /// Creates the adapter over a data-plane client.
    public init(client: OrchestratorClient) {
        self.client = client
    }

    public func projects() async throws -> [Project] {
        try await drain { cursor in
            try await client.listProjects(limit: Self.pageSize, cursor: cursor)
        }
    }

    public func chats(projectID: String) async throws -> [Chat] {
        try await drain { cursor in
            try await client.listChats(
                filter: .project(projectID),
                limit: Self.pageSize,
                cursor: cursor
            )
        }
    }

    public func tools() async throws -> [ToolCatalogEntry] {
        try await client.listTools()
    }

    public func globalToolPolicy() async throws -> [ToolPolicyEntry] {
        try await client.toolPolicy(scope: .global)
    }

    public func createProject(name: String) async throws -> Project {
        try await client.createProject(name: name)
    }

    public func updateProject(id: String, edit: ProjectEdit) async throws -> Project {
        try await client.updateProject(id: id, edit: edit)
    }

    public func deleteProject(id: String) async throws {
        try await client.deleteProject(id: id)
    }

    public func notes(projectID: String) async throws -> NotesView {
        try await client.listNotes(projectID: projectID)
    }

    public func editNote(id: String, content: String) async throws -> ProjectNote {
        try await client.editNote(id: id, content: content)
    }

    public func deleteNote(id: String) async throws {
        try await client.deleteNote(id: id)
    }

    /// Reads a paginated listing to its end, or to the page cap.
    ///
    /// - Parameter page: Fetches one page for a cursor (nil for the first page).
    /// - Returns: Every item read, in the endpoint's order.
    private func drain<Item>(
        _ page: (String?) async throws -> Page<Item>
    ) async throws -> [Item] {
        var items: [Item] = []
        var cursor: String?
        for _ in 0 ..< Self.maxPages {
            let current = try await page(cursor)
            items.append(contentsOf: current.items)
            guard let next = current.nextCursor else {
                return items
            }
            cursor = next
        }
        return items
    }
}
