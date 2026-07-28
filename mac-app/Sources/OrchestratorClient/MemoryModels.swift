// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import Foundation

/// One durable, cross-chat memory (`docs/specs/memory.md` section 1.3).
///
/// The `embedding` vector is deliberately absent from the wire shape and so from this
/// type: it is computed and held server-side only. A client that needs to know whether
/// a re-embed is pending reads `embeddingModel`.
public struct Memory: Sendable, Decodable, Identifiable, Equatable {
    /// Server-generated id.
    public let id: String
    /// The retrieval boundary this memory sits behind.
    public let scope: MemoryScope
    /// The owning project when `scope` is `project`, else nil.
    public let projectID: String?
    /// The memory text, plain prose.
    public let content: String
    /// How the memory came to exist.
    public let source: MemorySource
    /// The model id and revision behind the vector, or empty while a re-embed is due.
    public let embeddingModel: String
    /// Unix timestamp (seconds) when the memory was stored.
    public let createdAt: Double
    /// Unix timestamp (seconds) of the last content or scope edit.
    public let updatedAt: Double
    /// Unix timestamp (seconds) when it was last injected into a prompt, or nil.
    public let lastUsedAt: Double?
    /// How many times it has been injected into a prompt.
    public let useCount: Int
    /// When true, retention never auto-expires it (memory.md section 3).
    public let pinned: Bool

    /// Creates a memory value. The server mints these; this exists so a preview or a
    /// test double can build one without a round trip.
    public init(
        id: String,
        scope: MemoryScope,
        projectID: String?,
        content: String,
        source: MemorySource = .user,
        embeddingModel: String = "",
        createdAt: Double = 0,
        updatedAt: Double = 0,
        lastUsedAt: Double? = nil,
        useCount: Int = 0,
        pinned: Bool = false
    ) {
        self.id = id
        self.scope = scope
        self.projectID = projectID
        self.content = content
        self.source = source
        self.embeddingModel = embeddingModel
        self.createdAt = createdAt
        self.updatedAt = updatedAt
        self.lastUsedAt = lastUsedAt
        self.useCount = useCount
        self.pinned = pinned
    }

    private enum CodingKeys: String, CodingKey {
        case id
        case scope
        case projectID = "project_id"
        case content
        case source
        case embeddingModel = "embedding_model"
        case createdAt = "created_at"
        case updatedAt = "updated_at"
        case lastUsedAt = "last_used_at"
        case useCount = "use_count"
        case pinned
    }
}

/// A memory's retrieval boundary (memory.md section 2.1).
///
/// This is the hard scope filter, not a hint: a `project` memory is a candidate only in
/// chats of exactly that project, and a chat with no project sees `global` only.
public enum MemoryScope: String, Sendable, Decodable, Equatable {
    /// Visible to every chat, in every project and in none.
    case global
    /// Visible only to chats of the memory's own project.
    case project
}

/// How a memory came to exist (memory.md section 1.1).
///
/// `unknown` is the decoding fallback rather than a real source, on the same terms as
/// `ToolRisk.unknown`: an orchestrator newer than this app may name a source this build
/// has never heard of, and one such row must not make the whole listing undecodable.
public enum MemorySource: String, Sendable, Decodable, Equatable {
    /// The human typed or edited it.
    case user
    /// The model proposed it and the human confirmed (memory.md section 7).
    case assistant
    /// A bulk or migration write.
    case `import`
    /// A source this build does not recognize.
    case unknown

    public init(from decoder: Decoder) throws {
        let raw = try decoder.singleValueContainer().decode(String.self)
        self = MemorySource(rawValue: raw) ?? .unknown
    }
}

/// A scope together with the project it is coupled to.
///
/// `scope` and `project_id` are coupled in the contract (memory.md section 1.1): a
/// `project` memory must name a project and a `global` one must not. Carrying them as
/// one value rather than two independent fields makes the invalid pairing
/// unrepresentable in this client, so a coupling 422 cannot be produced by construction.
public enum MemoryScopeAssignment: Sendable, Hashable {
    /// Visible everywhere; no project.
    case global
    /// Visible only inside one project.
    case project(String)

    /// The `scope` literal for the wire.
    var scopeValue: String {
        switch self {
        case .global: MemoryScope.global.rawValue
        case .project: MemoryScope.project.rawValue
        }
    }

    /// The `project_id` for the wire, or nil when the key is omitted entirely.
    var projectID: String? {
        switch self {
        case .global: nil
        case let .project(id): id
        }
    }
}

/// Which memories a management listing covers (memory.md section 7).
///
/// The endpoint's two filters are independent query parameters, but only three
/// combinations are meaningful to a browsing surface, so they are named here rather
/// than left to the caller to pair correctly.
public enum MemoryFilter: Sendable, Hashable {
    /// Every stored memory, both scopes.
    case all
    /// Only the memories visible everywhere.
    case global
    /// Only the memories scoped to one project.
    case project(String)

    /// The query items this filter contributes, empty for `all`.
    var queryItems: [URLQueryItem] {
        switch self {
        case .all:
            []
        case .global:
            [URLQueryItem(name: "scope", value: MemoryScope.global.rawValue)]
        case let .project(id):
            [
                URLQueryItem(name: "scope", value: MemoryScope.project.rawValue),
                URLQueryItem(name: "project_id", value: id),
            ]
        }
    }
}

/// A partial edit of a memory, for `PATCH /v1/memories/{id}` (memory.md section 7).
///
/// Presence is what the contract keys on: an absent field leaves the stored value
/// alone. Unlike a project's instructions, no field here is nullable-and-clearable, so
/// a plain optional says everything, with one exception. Scope moves as a
/// `MemoryScopeAssignment` so the coupled `project_id` travels with it; a bare
/// `project_id` edit is not expressible, which is correct (the store reads a lone
/// `project_id: null` as "unchanged", never as "make this global").
public struct MemoryEdit: Sendable, Equatable {
    /// New content, or nil to leave it alone. Editing it re-embeds server-side.
    public var content: String?
    /// Where the memory moves to, or nil to leave its scope alone.
    public var scope: MemoryScopeAssignment?
    /// The new pinned flag, or nil to leave it alone.
    public var pinned: Bool?

    /// Creates an edit. Every field defaults to leaving the stored value alone.
    public init(content: String? = nil, scope: MemoryScopeAssignment? = nil, pinned: Bool? = nil) {
        self.content = content
        self.scope = scope
        self.pinned = pinned
    }

    /// Whether this edit would change nothing, so the round trip can be skipped.
    public var isEmpty: Bool {
        content == nil && scope == nil && pinned == nil
    }
}

/// The `GET /v1/memories` envelope (memory.md section 7).
///
/// A flat `data` array, not a cursor page: the corpus is user-sized and bounded by the
/// per-scope retention cap, so the server returns it whole.
struct MemoryListResponse: Decodable {
    let data: [Memory]
}

/// The `POST /v1/memories` body (memory.md section 7).
///
/// `project_id` is omitted rather than sent as null for a global memory: the server
/// forbids unknown fields and reads a present-but-null project as the coupling fault it
/// would be for a project memory, so omission is the honest encoding of "no project".
struct MemoryCreateBody: Encodable {
    let content: String
    let scope: MemoryScopeAssignment
    let source: String

    private enum CodingKeys: String, CodingKey {
        case content
        case scope
        case projectID = "project_id"
        case source
    }

    func encode(to encoder: Encoder) throws {
        var container = encoder.container(keyedBy: CodingKeys.self)
        try container.encode(content, forKey: .content)
        try container.encode(scope.scopeValue, forKey: .scope)
        try container.encodeIfPresent(scope.projectID, forKey: .projectID)
        try container.encode(source, forKey: .source)
    }
}

/// The `PATCH /v1/memories/{id}` body (memory.md section 7).
///
/// Hand-encoded rather than derived, because a synthesized `Encodable` would emit a key
/// for every nil optional and the contract needs an absent key to mean "unchanged".
struct MemoryUpdateBody: Encodable {
    let edit: MemoryEdit

    private enum CodingKeys: String, CodingKey {
        case content
        case scope
        case projectID = "project_id"
        case pinned
    }

    func encode(to encoder: Encoder) throws {
        var container = encoder.container(keyedBy: CodingKeys.self)
        try container.encodeIfPresent(edit.content, forKey: .content)
        if let scope = edit.scope {
            try container.encode(scope.scopeValue, forKey: .scope)
            // Omitted for a move to global: the store clears the stored project when
            // the scope flips to global with no project_id present, and sending an
            // explicit null would read as "leave the project alone" instead.
            try container.encodeIfPresent(scope.projectID, forKey: .projectID)
        }
        try container.encodeIfPresent(edit.pinned, forKey: .pinned)
    }
}
