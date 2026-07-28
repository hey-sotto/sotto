// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import Foundation

/// A page of list results with an opaque cursor (`docs/specs/data-and-rest.md` 3.4).
///
/// The cursor is meaningless to a client beyond passing it back unchanged; it is
/// nil once the listing is exhausted.
public struct Page<Item: Sendable & Decodable>: Sendable, Decodable {
    /// The resources on this page, in the endpoint's ordering.
    public let items: [Item]
    /// The cursor for the next page, or nil when there is none.
    public let nextCursor: String?

    private enum CodingKeys: String, CodingKey {
        case items
        case nextCursor = "next_cursor"
    }
}

/// A project: the group that scopes chats, instructions, and overrides (3.1).
public struct Project: Sendable, Decodable, Identifiable, Equatable {
    /// Server-generated id.
    public let id: String
    /// Human-readable project name.
    public let name: String
    /// Project-level system instructions, or nil.
    public let instructions: String?
    /// Per-project tool overrides, by tool id.
    public let toolOverrides: [String: Bool]
    /// Unix timestamp (seconds) when the project was created.
    public let createdAt: Double

    private enum CodingKeys: String, CodingKey {
        case id
        case name
        case instructions
        case toolOverrides = "tool_overrides"
        case createdAt = "created_at"
    }
}

/// A chat thread's metadata (3.2). Messages are fetched separately, so a chat list
/// stays bounded no matter how long the conversations are.
public struct Chat: Sendable, Decodable, Identifiable, Equatable {
    /// Server-generated id.
    public let id: String
    /// The owning project, or nil for a project-less chat.
    public let projectID: String?
    /// The chat title, or nil for an untitled chat.
    public let title: String?
    /// Unix timestamp (seconds) when the chat was created.
    public let createdAt: Double

    /// Creates a chat value. The server mints these; this exists so a preview, a
    /// test double, or an optimistic local row can build one without a round trip.
    public init(id: String, projectID: String?, title: String?, createdAt: Double) {
        self.id = id
        self.projectID = projectID
        self.title = title
        self.createdAt = createdAt
    }

    private enum CodingKeys: String, CodingKey {
        case id
        case projectID = "project_id"
        case title
        case createdAt = "created_at"
    }
}

/// One stored message in a chat (3.3).
public struct Message: Sendable, Decodable, Identifiable, Equatable {
    /// Server-generated id.
    public let id: String
    /// The owning chat.
    public let chatID: String
    /// One of `system`, `user`, `assistant`, `tool`.
    public let role: String
    /// The textual content. May be empty, never null.
    public let content: String
    /// Unix timestamp (seconds) when the message was recorded.
    public let createdAt: Double

    /// Creates a message value, for a preview or a test double.
    public init(id: String, chatID: String, role: String, content: String, createdAt: Double) {
        self.id = id
        self.chatID = chatID
        self.role = role
        self.content = content
        self.createdAt = createdAt
    }

    private enum CodingKeys: String, CodingKey {
        case id
        case chatID = "chat_id"
        case role
        case content
        case createdAt = "created_at"
    }
}

/// The liveness probe's answer (`GET /health`).
public struct HealthStatus: Sendable, Decodable, Equatable {
    /// The reported status, `ok` when the service is alive.
    public let status: String
    /// The orchestrator package version, absent on older builds.
    public let version: String?
}

/// Which chats a listing covers (`docs/specs/data-and-rest.md` section 4.5).
///
/// The three cases are distinct on the wire: an absent `project_id` means every
/// chat, the literal `none` means only project-less chats, and an id scopes to that
/// project. Modeling it as an enum keeps "all" from silently collapsing into
/// "project-less", which a plain optional would invite.
public enum ChatFilter: Sendable, Equatable {
    /// Every chat, unfiltered.
    case all
    /// Only chats that belong to no project.
    case projectLess
    /// Only chats in one project.
    case project(String)

    /// The `project_id` query value, or nil when the parameter is omitted.
    var queryValue: String? {
        switch self {
        case .all: nil
        case .projectLess: OrchestratorConstants.projectLessLiteral
        case let .project(id): id
        }
    }
}

/// The `POST /v1/projects` body (data-and-rest.md section 4.1).
struct ProjectCreateBody: Encodable {
    let name: String
    let instructions: String?
    let toolOverrides: [String: Bool]?

    private enum CodingKeys: String, CodingKey {
        case name
        case instructions
        case toolOverrides = "tool_overrides"
    }
}

/// The `POST /v1/chats` body (data-and-rest.md section 4.4).
struct ChatCreateBody: Encodable {
    let projectID: String?
    let title: String?

    private enum CodingKeys: String, CodingKey {
        case projectID = "project_id"
        case title
    }
}

/// The `PATCH /v1/chats/{id}` body (data-and-rest.md section 4.8).
struct ChatRenameBody: Encodable {
    let title: String?
}
