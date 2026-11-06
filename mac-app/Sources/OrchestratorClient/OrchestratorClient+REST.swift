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

    /// Deletes a project and everything in it (data-and-rest.md section 4.12).
    ///
    /// The delete cascades: the project's chats, their messages, its notes, its tool
    /// policies, and its memories go with it.
    func deleteProject(id: String) async throws {
        try await sendExpectingNoBody(method: "DELETE", path: apiPath("/projects/\(escapePathComponent(id))"))
    }

    // MARK: - Notes

    /// Lists a project's live notes and sizes its notes block (data-and-rest.md 4.13).
    func listNotes(projectID: String) async throws -> NotesView {
        try await get(path: apiPath("/projects/\(escapePathComponent(projectID))/notes"))
    }

    /// Replaces a note's text as the owner (data-and-rest.md section 4.14).
    ///
    /// The note becomes owner-edited, so extraction never rewrites it.
    func editNote(id: String, content: String) async throws -> ProjectNote {
        try await send(
            method: "PATCH",
            path: apiPath("/notes/\(escapePathComponent(id))"),
            body: NoteEditBody(content: content)
        )
    }

    /// Deletes a note (data-and-rest.md section 4.15).
    func deleteNote(id: String) async throws {
        try await sendExpectingNoBody(method: "DELETE", path: apiPath("/notes/\(escapePathComponent(id))"))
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

    /// Lists chats, most recently active first, optionally scoped (data-and-rest.md 4.5).
    ///
    /// - Parameters:
    ///   - filter: Which chats to cover. Defaults to all of them.
    ///   - visibility: Whether hidden voice chats are included. Defaults to the chat
    ///     list without them, which is what the route answers with no `hidden` at all.
    ///   - limit: Page size, 1 to 200.
    ///   - cursor: An opaque cursor from a previous page, or nil for the first.
    func listChats(
        filter: ChatFilter = .all,
        visibility: ChatVisibility = .visible,
        limit: Int = 50,
        cursor: String? = nil
    ) async throws -> Page<Chat> {
        var query: [URLQueryItem] = []
        if let value = filter.queryValue {
            query.append(URLQueryItem(name: "project_id", value: value))
        }
        if let value = visibility.queryValue {
            query.append(URLQueryItem(name: "hidden", value: value))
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
    /// The title always travels as an explicit key: a new title as a string, a clear as
    /// `"title": null`. An empty body is never sent for it.
    ///
    /// - Parameters:
    ///   - id: The chat to rename.
    ///   - title: The new title. Nil clears it, leaving the chat untitled.
    func renameChat(id: String, title: String?) async throws -> Chat {
        try await patchChat(id: id, body: ChatUpdateBody(title: title.map { .set($0) } ?? .cleared))
    }

    /// Pins, keeps, shares, or moves a chat (data-and-rest.md section 4.8).
    ///
    /// Only the arguments given are sent, and the route changes only the keys present.
    /// With every argument nil there is nothing to change, so the chat is read instead
    /// of patched: a brain from before the chat-organization release reads an empty
    /// body as "clear the title".
    ///
    /// - Parameters:
    ///   - id: The chat to update.
    ///   - pinned: Pin or unpin it.
    ///   - hidden: Only `false` is accepted: it keeps a hidden voice chat ("Keep").
    ///   - shared: Share it with its project's notes, or make it private. Only a chat
    ///     in a project other than the default one can be shared.
    ///   - projectID: Move it into this project. To take a chat out of its project,
    ///     name the default project (`Project.isDefault`); never nil on the wire.
    func updateChat(
        id: String,
        pinned: Bool? = nil,
        hidden: Bool? = nil,
        shared: Bool? = nil,
        projectID: String? = nil
    ) async throws -> Chat {
        let body = ChatUpdateBody(pinned: pinned, hidden: hidden, shared: shared, projectID: projectID)
        guard !body.isEmpty else {
            return try await chat(id: id)
        }
        return try await patchChat(id: id, body: body)
    }

    /// Asks the Mac to warm the prompt the chat's next turn will use
    /// (data-and-rest.md section 4.16). Answers at once; the warm runs in the background.
    func warmChat(id: String) async throws {
        try await sendExpectingNoBody(method: "POST", path: apiPath("/chats/\(escapePathComponent(id))/warm"))
    }

    /// Deletes a chat, its messages, and its notes (data-and-rest.md section 4.9).
    func deleteChat(id: String) async throws {
        try await sendExpectingNoBody(method: "DELETE", path: apiPath("/chats/\(escapePathComponent(id))"))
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

    // MARK: - Plumbing

    /// Sends one chat patch and decodes the updated chat.
    private func patchChat(id: String, body: ChatUpdateBody) async throws -> Chat {
        try await send(method: "PATCH", path: apiPath("/chats/\(escapePathComponent(id))"), body: body)
    }

    /// Issues a bodyless request whose success carries no body (a 202 or a 204).
    private func sendExpectingNoBody(method: String, path: String) async throws {
        let request = try await makeRequest(method: method, path: path)
        let response = try await transport.send(request)
        guard (200 ..< 300).contains(response.status) else {
            throw OrchestratorError.fromResponse(status: response.status, body: response.body)
        }
    }
}
