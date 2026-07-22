// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import Foundation

/// The projects, chats, and messages management surface
/// (`docs/specs/data-and-rest.md` section 4). Split from the actor's core so each
/// file stays one readable surface; the shared request plumbing lives in
/// `OrchestratorClient.swift`.
public extension OrchestratorClient {
    // MARK: - Projects

    /// Lists projects, most recent first (data-and-rest.md section 4.2).
    ///
    /// - Parameters:
    ///   - limit: Page size, 1 to 200.
    ///   - cursor: An opaque cursor from a previous page, or nil for the first.
    func listProjects(limit: Int = 50, cursor: String? = nil) async throws -> Page<Project> {
        try await get(path: apiPath("/projects"), query: pageQuery(limit: limit, cursor: cursor))
    }

    /// Creates a project (data-and-rest.md section 4.1).
    ///
    /// - Parameters:
    ///   - name: The project name, 1 to 200 characters.
    ///   - instructions: Optional project-level system instructions.
    ///   - toolOverrides: Optional per-project tool overrides, by tool id.
    func createProject(
        name: String,
        instructions: String? = nil,
        toolOverrides: [String: Bool]? = nil
    ) async throws -> Project {
        try await send(
            method: "POST",
            path: apiPath("/projects"),
            body: ProjectCreateBody(name: name, instructions: instructions, toolOverrides: toolOverrides)
        )
    }

    /// Fetches one project (data-and-rest.md section 4.3).
    func project(id: String) async throws -> Project {
        try await get(path: apiPath("/projects/\(escapePathComponent(id))"))
    }

    // MARK: - Chats

    /// Lists chats, most recent first, optionally scoped (data-and-rest.md 4.5).
    ///
    /// - Parameters:
    ///   - filter: Which chats to cover. Defaults to all of them.
    ///   - limit: Page size, 1 to 200.
    ///   - cursor: An opaque cursor from a previous page, or nil for the first.
    func listChats(
        filter: ChatFilter = .all,
        limit: Int = 50,
        cursor: String? = nil
    ) async throws -> Page<Chat> {
        var query: [URLQueryItem] = []
        if let value = filter.queryValue {
            query.append(URLQueryItem(name: "project_id", value: value))
        }
        query.append(contentsOf: pageQuery(limit: limit, cursor: cursor))
        return try await get(path: apiPath("/chats"), query: query)
    }

    /// Creates a chat, optionally inside a project (data-and-rest.md section 4.4).
    func createChat(projectID: String? = nil, title: String? = nil) async throws -> Chat {
        try await send(
            method: "POST",
            path: apiPath("/chats"),
            body: ChatCreateBody(projectID: projectID, title: title)
        )
    }

    /// Fetches one chat's metadata (data-and-rest.md section 4.6).
    func chat(id: String) async throws -> Chat {
        try await get(path: apiPath("/chats/\(escapePathComponent(id))"))
    }

    /// Renames a chat (data-and-rest.md section 4.8).
    ///
    /// - Parameters:
    ///   - id: The chat to rename.
    ///   - title: The new title. Nil clears it, leaving the chat untitled.
    func renameChat(id: String, title: String?) async throws -> Chat {
        try await send(
            method: "PATCH",
            path: apiPath("/chats/\(escapePathComponent(id))"),
            body: ChatRenameBody(title: title)
        )
    }

    /// Deletes a chat and its messages (data-and-rest.md section 4.9).
    func deleteChat(id: String) async throws {
        let request = try await makeRequest(
            method: "DELETE",
            path: apiPath("/chats/\(escapePathComponent(id))")
        )
        let response = try await transport.send(request)
        guard (200 ..< 300).contains(response.status) else {
            throw OrchestratorError.fromResponse(status: response.status, body: response.body)
        }
    }

    /// Lists a chat's messages oldest first (data-and-rest.md section 4.7).
    func listMessages(
        chatID: String,
        limit: Int = 50,
        cursor: String? = nil
    ) async throws -> Page<Message> {
        try await get(
            path: apiPath("/chats/\(escapePathComponent(chatID))/messages"),
            query: pageQuery(limit: limit, cursor: cursor)
        )
    }
}
