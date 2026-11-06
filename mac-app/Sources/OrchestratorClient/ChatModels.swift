// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import Foundation

/// A chat thread's metadata (3.2). Messages are fetched separately, so a chat list
/// stays bounded no matter how long the conversations are.
///
/// The organization fields (origin, hidden, pinned, shared, activity, turn count)
/// decode with their documented defaults when absent, so an orchestrator that predates
/// them still lists: every chat then reads as an ordinary, unpinned, private app chat
/// whose last activity is its creation.
public struct Chat: Sendable, Decodable, Identifiable, Equatable {
    /// Server-generated id.
    public let id: String
    /// The owning project, or nil for a project-less chat.
    public let projectID: String?
    /// The chat title, or nil for an untitled chat.
    public let title: String?
    /// Unix timestamp (seconds) when the chat was created.
    public let createdAt: Double
    /// Where the chat started: `app`, or `wake` for a "Hey Sotto" chat.
    public let origin: String
    /// Whether this is a voice chat kept out of the chat list (the "Voice commands").
    public let hidden: Bool
    /// Whether the owner pinned the chat.
    public let pinned: Bool
    /// Whether the chat feeds its project's notes.
    public let shared: Bool
    /// Unix timestamp (seconds) of the newest turn, or `createdAt` before the first.
    /// Every chat list sorts on it, newest first.
    public let lastActivityAt: Double
    /// How many user turns the chat has recorded.
    public let userTurns: Int

    /// Creates a chat value. The server mints these; this exists so a preview, a
    /// test double, or an optimistic local row can build one without a round trip.
    public init(
        id: String,
        projectID: String?,
        title: String?,
        createdAt: Double,
        origin: String = "app",
        hidden: Bool = false,
        pinned: Bool = false,
        shared: Bool = false,
        lastActivityAt: Double? = nil,
        userTurns: Int = 0
    ) {
        self.id = id
        self.projectID = projectID
        self.title = title
        self.createdAt = createdAt
        self.origin = origin
        self.hidden = hidden
        self.pinned = pinned
        self.shared = shared
        self.lastActivityAt = lastActivityAt ?? createdAt
        self.userTurns = userTurns
    }

    public init(from decoder: Decoder) throws {
        let container = try decoder.container(keyedBy: CodingKeys.self)
        id = try container.decode(String.self, forKey: .id)
        projectID = try container.decodeIfPresent(String.self, forKey: .projectID)
        title = try container.decodeIfPresent(String.self, forKey: .title)
        createdAt = try container.decode(Double.self, forKey: .createdAt)
        origin = try container.decodeIfPresent(String.self, forKey: .origin) ?? "app"
        hidden = try container.decodeIfPresent(Bool.self, forKey: .hidden) ?? false
        pinned = try container.decodeIfPresent(Bool.self, forKey: .pinned) ?? false
        shared = try container.decodeIfPresent(Bool.self, forKey: .shared) ?? false
        lastActivityAt = try container.decodeIfPresent(Double.self, forKey: .lastActivityAt) ?? createdAt
        userTurns = try container.decodeIfPresent(Int.self, forKey: .userTurns) ?? 0
    }

    private enum CodingKeys: String, CodingKey {
        case id
        case projectID = "project_id"
        case title
        case createdAt = "created_at"
        case origin
        case hidden
        case pinned
        case shared
        case lastActivityAt = "last_activity_at"
        case userTurns = "user_turns"
    }
}

/// One short note a shared chat contributed to its project (data-and-rest.md 3.5).
public struct ProjectNote: Sendable, Decodable, Identifiable, Equatable {
    /// Server-generated id.
    public let id: String
    /// The project the note belongs to.
    public let projectID: String
    /// The chat the note came from, or nil for a note with no source chat.
    public let chatID: String?
    /// That chat's title, read at request time, or nil.
    public let chatTitle: String?
    /// The note text, one line.
    public let content: String
    /// Unix timestamp (seconds) when the note was written.
    public let createdAt: Double
    /// Unix timestamp (seconds) of the last change.
    public let updatedAt: Double
    /// Whether the owner edited the note, which fixes it against extraction.
    public let ownerEdited: Bool

    /// Creates a note value, for a preview or a test double.
    public init(
        id: String,
        projectID: String,
        chatID: String?,
        chatTitle: String?,
        content: String,
        createdAt: Double,
        updatedAt: Double? = nil,
        ownerEdited: Bool = false
    ) {
        self.id = id
        self.projectID = projectID
        self.chatID = chatID
        self.chatTitle = chatTitle
        self.content = content
        self.createdAt = createdAt
        self.updatedAt = updatedAt ?? createdAt
        self.ownerEdited = ownerEdited
    }

    private enum CodingKeys: String, CodingKey {
        case id
        case projectID = "project_id"
        case chatID = "chat_id"
        case chatTitle = "chat_title"
        case content
        case createdAt = "created_at"
        case updatedAt = "updated_at"
        case ownerEdited = "owner_edited"
    }
}

/// A project's live notes and the size of the block they render to
/// (`GET /v1/projects/{id}/notes`, data-and-rest.md 4.13).
public struct NotesView: Sendable, Decodable, Equatable {
    /// The live notes, oldest first.
    public let notes: [ProjectNote]
    /// The estimated size of the rendered notes block, in tokens.
    public let tokensUsed: Int
    /// The size the block is held under, in tokens.
    public let tokenCap: Int

    /// Creates a notes view, for a preview or a test double.
    public init(notes: [ProjectNote], tokensUsed: Int, tokenCap: Int) {
        self.notes = notes
        self.tokensUsed = tokensUsed
        self.tokenCap = tokenCap
    }

    private enum CodingKeys: String, CodingKey {
        case notes
        case tokensUsed = "tokens_used"
        case tokenCap = "token_cap"
    }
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

/// Which chats a listing covers by visibility (data-and-rest.md section 4.5).
///
/// Absent and `false` mean the same thing on the wire (the chat list without hidden
/// voice chats), so `visible` omits the parameter, which keeps every caller that
/// predates voice chats sending exactly what it sent before.
public enum ChatVisibility: Sendable, Equatable {
    /// The chat list: hidden voice chats left out.
    case visible
    /// Only the hidden voice chats (the "Voice commands").
    case hiddenOnly
    /// Both, in one read.
    case any

    /// The `hidden` query value, or nil when the parameter is omitted.
    var queryValue: String? {
        switch self {
        case .visible: nil
        case .hiddenOnly: "true"
        case .any: "any"
        }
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
///
/// Hand-encoded for the same reason as `ProjectUpdateBody`: the route keys on
/// presence, so an omitted key leaves a field alone and an explicit `"title": null`
/// clears the title. A body with no keys at all is never built for the wire: the route
/// now reads `{}` as a no-op, but a brain from before the chat-organization release
/// reads it as "clear the title".
struct ChatUpdateBody: Encodable, Equatable {
    var title: FieldEdit<String> = .unchanged
    var pinned: Bool?
    var hidden: Bool?
    var shared: Bool?
    var projectID: String?

    /// Whether the body would carry no key, which an older brain reads as a title clear.
    var isEmpty: Bool {
        title == .unchanged && pinned == nil && hidden == nil && shared == nil && projectID == nil
    }

    private enum CodingKeys: String, CodingKey {
        case title
        case pinned
        case hidden
        case shared
        case projectID = "project_id"
    }

    func encode(to encoder: Encoder) throws {
        var container = encoder.container(keyedBy: CodingKeys.self)
        switch title {
        case .unchanged:
            break
        case let .set(value):
            try container.encode(value, forKey: .title)
        case .cleared:
            try container.encodeNil(forKey: .title)
        }
        try container.encodeIfPresent(pinned, forKey: .pinned)
        try container.encodeIfPresent(hidden, forKey: .hidden)
        try container.encodeIfPresent(shared, forKey: .shared)
        try container.encodeIfPresent(projectID, forKey: .projectID)
    }
}

/// The `PATCH /v1/notes/{id}` body (data-and-rest.md section 4.14).
struct NoteEditBody: Encodable {
    let content: String
}
