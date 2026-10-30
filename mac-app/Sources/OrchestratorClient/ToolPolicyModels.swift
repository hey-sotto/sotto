// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import Foundation

/// Which scope a policy read covers (tools.md section 4.4).
///
/// Chat is absent on purpose: the route refuses it, since a chat's rows are per-turn
/// state and not a setting.
public enum ToolPolicyScope: Sendable, Equatable {
    /// The account-wide scope.
    case global
    /// One project, by id.
    case project(String)

    /// The query items the route reads this scope from.
    var queryItems: [URLQueryItem] {
        switch self {
        case .global:
            [URLQueryItem(name: "scope", value: "global")]
        case let .project(id):
            [URLQueryItem(name: "scope", value: "project"), URLQueryItem(name: "scope_id", value: id)]
        }
    }
}

/// One tool in the `GET /v1/tools/policy` answer (tools.md section 4.4).
public struct ToolPolicyEntry: Sendable, Decodable, Equatable, Identifiable {
    /// The row stored at exactly the requested scope.
    public struct Row: Sendable, Decodable, Equatable {
        /// Whether this scope enables the tool.
        public let enabled: Bool
        /// The confirmation override, or nil when the risk tier decides.
        public let confirm: String?

        /// Creates a row value. The orchestrator answers these; this exists for tests.
        public init(enabled: Bool, confirm: String? = nil) {
            self.enabled = enabled
            self.confirm = confirm
        }
    }

    /// The tool's registry name.
    public let name: String
    /// Where the tool runs: `phone` or `mac`.
    public let executor: String
    /// The row stored at this scope, or nil when the scope states nothing (it inherits).
    public let row: Row?
    /// What a turn at this scope would decide, including inherited verdicts and the
    /// withholding of `web_search` while no search backend is configured.
    public let effective: Bool

    /// The registry name is the identity.
    public var id: String {
        name
    }

    /// Creates an entry. The orchestrator answers these; this exists for tests.
    public init(name: String, executor: String, row: Row?, effective: Bool) {
        self.name = name
        self.executor = executor
        self.row = row
        self.effective = effective
    }
}

/// The `GET /v1/tools/policy` envelope.
struct ToolPolicyResponse: Decodable {
    let tools: [ToolPolicyEntry]
}
