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

    /// Creates a project value. The server mints these; this exists so a preview or a
    /// test double can build one without a round trip.
    public init(
        id: String,
        name: String,
        instructions: String?,
        toolOverrides: [String: Bool],
        createdAt: Double
    ) {
        self.id = id
        self.name = name
        self.instructions = instructions
        self.toolOverrides = toolOverrides
        self.createdAt = createdAt
    }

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

/// A partial edit of a project, for `PATCH /v1/projects/{id}` (4.11).
///
/// The contract keys on **presence**, not on nullness: an absent key leaves the stored
/// value alone, a present one replaces it, and a present `null` clears it. This type
/// carries that three-way distinction so the caller states its intent once and the
/// encoding follows.
///
/// Only `instructions` needs all three states, so only it is a `FieldEdit`. A project
/// always has a `name` (an explicit null is a 422), and clearing `toolOverrides` is
/// just setting it to `[:]`, so for those two a plain nil means "leave it alone".
///
/// `memoryOverrides` is deliberately not editable here: the per-project memory knobs
/// belong to the Memory surface, and a Projects pane that round-tripped them would be
/// guessing at values it does not render.
public struct ProjectEdit: Sendable, Equatable {
    /// The new name, or nil to leave it unchanged.
    public var name: String?
    /// What to do with the project instructions.
    public var instructions: FieldEdit<String>
    /// The replacement override map (a replacement, not a merge), or nil to leave it.
    public var toolOverrides: [String: Bool]?

    /// Creates an edit. Every field defaults to leaving the stored value alone.
    public init(
        name: String? = nil,
        instructions: FieldEdit<String> = .unchanged,
        toolOverrides: [String: Bool]? = nil
    ) {
        self.name = name
        self.instructions = instructions
        self.toolOverrides = toolOverrides
    }

    /// Whether this edit would change nothing, so the round trip can be skipped.
    public var isEmpty: Bool {
        name == nil && instructions == .unchanged && toolOverrides == nil
    }
}

/// What a partial update does to one nullable field.
public enum FieldEdit<Value: Sendable & Equatable>: Sendable, Equatable {
    /// Leave the stored value alone (the key is omitted from the body).
    case unchanged
    /// Replace the stored value.
    case set(Value)
    /// Clear the stored value (the key is sent as an explicit null).
    case cleared
}

/// One tool as the catalog read describes it (`docs/specs/tools.md` section 4.5).
///
/// The descriptor's callable JSON Schema is not part of this: it exists so the model
/// can invoke the tool, and a toggle list has no use for it. Enablement is likewise
/// absent, because it is per scope and resolved separately (section 4.2).
public struct ToolCatalogEntry: Sendable, Decodable, Identifiable, Equatable {
    /// The stable snake_case machine id, and the key an override map uses.
    public let name: String
    /// The human label for a toggle row.
    public let displayName: String
    /// The one-line blurb shown under the label.
    public let description: String
    /// The risk tier (tools.md section 5).
    public let risk: ToolRisk
    /// Where the tool runs: `phone` round-trips to the device, `mac` runs in-process.
    public let executor: String
    /// The OS permission, Shizuku capability, or `server`.
    public let backedBy: String
    /// The capability key the phone reports as granted, or nil for a Mac-side tool.
    public let capability: String?

    /// The registry name is the identity, so a list renders without a synthetic id.
    public var id: String {
        name
    }

    /// Creates a catalog entry. The orchestrator answers these; this exists so a
    /// preview or a test double can build one without a round trip.
    public init(
        name: String,
        displayName: String,
        description: String,
        risk: ToolRisk,
        executor: String,
        backedBy: String,
        capability: String?
    ) {
        self.name = name
        self.displayName = displayName
        self.description = description
        self.risk = risk
        self.executor = executor
        self.backedBy = backedBy
        self.capability = capability
    }

    private enum CodingKeys: String, CodingKey {
        case name
        case displayName = "display_name"
        case description
        case risk
        case executor
        case backedBy = "backed_by"
        case capability
    }
}

/// A tool's risk tier (`docs/specs/tools.md` section 5).
///
/// `unknown` is the decoding fallback rather than a tier: an orchestrator newer than
/// this app may name a tier this build has never heard of, and one such tool must not
/// make the whole catalog undecodable. It renders as the most cautious thing the app
/// can honestly say.
public enum ToolRisk: String, Sendable, Decodable, Equatable {
    case low
    case medium
    case high
    case unknown

    public init(from decoder: Decoder) throws {
        let raw = try decoder.singleValueContainer().decode(String.self)
        self = ToolRisk(rawValue: raw) ?? .unknown
    }
}

/// The `GET /v1/tools` envelope (tools.md section 4.5).
struct ToolCatalogResponse: Decodable {
    let tools: [ToolCatalogEntry]
}

/// A per-scope confirmation override (tools.md section 5).
///
/// Absent (nil at the call site) inherits the tool's risk tier default, which is what
/// a settings surface should send unless the operator deliberately overrode it.
public enum ToolConfirmation: String, Sendable, Equatable {
    /// Confirm every use, whatever the tier says.
    case always
    /// Never confirm, whatever the tier says.
    case never
}

/// The stored `tool_policy` row a write-through returns (tools.md section 4.2).
public struct ToolPolicyRecord: Sendable, Decodable, Equatable {
    /// The tool's registry name.
    public let toolName: String
    /// The stored scope: `global`, `project`, or `chat`.
    public let scope: String
    /// The project or chat id, or nil for the global scope.
    public let scopeID: String?
    /// Whether this scope enables the tool.
    public let enabled: Bool
    /// The confirmation override, or nil when the risk tier decides.
    public let confirm: String?
    /// The stored last-write-wins timestamp, in Unix seconds.
    public let updatedAt: Double

    private enum CodingKeys: String, CodingKey {
        case toolName = "tool_name"
        case scope
        case scopeID = "scope_id"
        case enabled
        case confirm
        case updatedAt = "updated_at"
    }
}

/// The `PUT /v1/tools/policy` body (tools.md section 4.1).
///
/// Global scope only, which is all the mac-app writes: a per-project override travels
/// on the project itself (`PATCH /v1/projects/{id}`), not through this route. The
/// optionals are omitted rather than sent as null, which is how the route reads
/// "inherit the tier default" and "stamp the timestamp at receipt"; the body forbids
/// unknown keys, so nothing else may be added here.
struct ToolPolicyBody: Encodable {
    let toolName: String
    let enabled: Bool
    let confirm: String?
    let scope = "global"

    private enum CodingKeys: String, CodingKey {
        case toolName = "tool_name"
        case enabled
        case confirm
        case scope
    }
}

/// The `PATCH /v1/projects/{project_id}` body (data-and-rest.md section 4.11).
///
/// Hand-encoded rather than derived: the contract needs an omitted key and an explicit
/// null to mean different things, and a synthesized `Encodable` cannot express both
/// from one optional property.
struct ProjectUpdateBody: Encodable {
    let edit: ProjectEdit

    private enum CodingKeys: String, CodingKey {
        case name
        case instructions
        case toolOverrides = "tool_overrides"
    }

    func encode(to encoder: Encoder) throws {
        var container = encoder.container(keyedBy: CodingKeys.self)
        try container.encodeIfPresent(edit.name, forKey: .name)
        switch edit.instructions {
        case .unchanged:
            break
        case let .set(value):
            try container.encode(value, forKey: .instructions)
        case .cleared:
            try container.encodeNil(forKey: .instructions)
        }
        try container.encodeIfPresent(edit.toolOverrides, forKey: .toolOverrides)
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
