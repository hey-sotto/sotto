// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import Foundation
import OrchestratorClient

/// Who wrote one transcript line.
///
/// The four roles of `docs/specs/data-and-rest.md` section 3.3 plus an `other` case, so
/// a role a future server adds renders as an unknown-but-labeled line instead of being
/// dropped from a conversation the user is reading.
public enum TranscriptAuthor: Sendable, Equatable, Hashable {
    /// The human.
    case user
    /// Sotto.
    case assistant
    /// A stored system instruction.
    case system
    /// A tool call or its result.
    case tool
    /// A role this build does not know, kept verbatim.
    case other(String)

    /// Reads an author from a stored message's role.
    public init(role: String) {
        switch role.lowercased() {
        case "user": self = .user
        case "assistant": self = .assistant
        case "system": self = .system
        case "tool": self = .tool
        default: self = .other(role)
        }
    }

    /// The wire role this author is written back as.
    public var role: String {
        switch self {
        case .user: "user"
        case .assistant: "assistant"
        case .system: "system"
        case .tool: "tool"
        case let .other(role): role
        }
    }

    /// The label shown beside a non-conversational line.
    public var label: String {
        switch self {
        case .user: "You"
        case .assistant: "Sotto"
        case .system: "System"
        case .tool: "Tool"
        case let .other(role): role.capitalized
        }
    }

    /// Whether this line is one of the two conversational sides, drawn as a bubble.
    ///
    /// The others (a stored system instruction, a tool result) are shown as compact
    /// muted rows: present, because the transcript is the durable record, but not
    /// competing with the conversation.
    public var isConversational: Bool {
        self == .user || self == .assistant
    }
}

/// One line of the rendered transcript.
///
/// This is not `Message`: a line can be in flight (an assistant reply still streaming,
/// with no server id and no `created_at` yet), so the view needs a shape that covers
/// both a stored message and a partial one.
public struct TranscriptEntry: Sendable, Equatable, Identifiable {
    /// A stable id for the list: the server message id, or a local id for a line that
    /// has not been persisted yet.
    public let id: String
    /// Who wrote the line.
    public let author: TranscriptAuthor
    /// The text so far. Grows while `isStreaming` is true.
    public var text: String
    /// Whether tokens are still arriving for this line.
    public var isStreaming: Bool

    /// Creates an entry.
    public init(id: String, author: TranscriptAuthor, text: String, isStreaming: Bool = false) {
        self.id = id
        self.author = author
        self.text = text
        self.isStreaming = isStreaming
    }

    /// Renders one stored message.
    public init(_ message: Message) {
        self.init(id: message.id, author: TranscriptAuthor(role: message.role), text: message.content)
    }
}
