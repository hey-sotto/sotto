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

    /// Updates a project's mutable fields (data-and-rest.md section 4.11).
    ///
    /// - Parameters:
    ///   - id: The project to update.
    ///   - edit: Which fields to change. Anything left at its default is not sent, and
    ///     so is left alone server-side.
    func updateProject(id: String, edit: ProjectEdit) async throws -> Project {
        try await send(
            method: "PATCH",
            path: apiPath("/projects/\(escapePathComponent(id))"),
            body: ProjectUpdateBody(edit: edit)
        )
    }

    /// Deletes a project (data-and-rest.md section 4.12).
    ///
    /// The project's chats are **not** deleted with it: they survive as project-less
    /// chats, keeping their messages. Deleting a conversation is `deleteChat`.
    func deleteProject(id: String) async throws {
        let request = try await makeRequest(
            method: "DELETE",
            path: apiPath("/projects/\(escapePathComponent(id))")
        )
        let response = try await transport.send(request)
        guard (200 ..< 300).contains(response.status) else {
            throw OrchestratorError.fromResponse(status: response.status, body: response.body)
        }
    }

    // MARK: - Tools

    /// Lists every registered tool (`docs/specs/tools.md` section 4.5).
    ///
    /// The catalog is what a per-scope override editor renders rows from. It carries no
    /// enablement: that is per scope and read or written separately.
    func listTools() async throws -> [ToolCatalogEntry] {
        let response: ToolCatalogResponse = try await get(path: apiPath("/tools"))
        return response.tools
    }

    /// Reads every tool's stored row and effective enablement at one scope
    /// (`docs/specs/tools.md` section 4.4, `GET /v1/tools/policy`).
    ///
    /// The read side of `setToolPolicy`: a settings surface renders its toggles from
    /// this instead of echoing what it last wrote, and a project view reads the
    /// inherited verdict off `effective` where the project holds no row.
    ///
    /// - Parameter scope: The scope to read. Defaults to the global one.
    /// - Returns: One entry per live registry tool, in registry order.
    func toolPolicy(scope: ToolPolicyScope = .global) async throws -> [ToolPolicyEntry] {
        let response: ToolPolicyResponse = try await get(path: apiPath("/tools/policy"), query: scope.queryItems)
        return response.tools
    }

    /// Writes a tool's global default through to the canonical policy store
    /// (`docs/specs/tools.md` section 4.1, `PUT /v1/tools/policy`).
    ///
    /// The interim data-plane binding of the write-through, the same one the phone's
    /// Tools screen used before its edits became `tool_toggle` sync records. It stays
    /// the mac-app's way to set enablement; `toolPolicy(scope:)` is its read side.
    ///
    /// The timestamp is not sent. The route stamps it at receipt, and since this writer
    /// and the store are the same machine, a locally skewed clock would otherwise make
    /// every later phone edit lose the last-write-wins comparison.
    ///
    /// - Parameters:
    ///   - tool: The tool's registry name.
    ///   - enabled: Whether the global scope enables it.
    ///   - confirm: A confirmation override, or nil to inherit the risk tier's default.
    /// - Returns: The stored row (the winning one, when a stale edit is rejected).
    func setToolPolicy(
        tool: String,
        enabled: Bool,
        confirm: ToolConfirmation? = nil
    ) async throws -> ToolPolicyRecord {
        try await send(
            method: "PUT",
            path: apiPath("/tools/policy"),
            body: ToolPolicyBody(toolName: tool, enabled: enabled, confirm: confirm?.rawValue)
        )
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
