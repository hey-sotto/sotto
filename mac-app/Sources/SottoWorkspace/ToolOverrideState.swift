// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

/// What a project's `tool_overrides` map says about one tool.
///
/// Three states, not a checkbox, because the map has three: a tool can be absent from
/// it, present and true, or present and false. Removing a key is the only way back to
/// the map a fresh project has, and a two-state toggle could not express it.
///
/// **What "default" means.** `docs/specs/tools.md` section 4.2 defines enablement as
/// narrowest-scope-first over the `tool_policy` table (chat beats project beats
/// global), and the agent loop resolves every turn that way. An absent project override
/// therefore lets the account-wide setting decide, and the segment says what that
/// currently is ("Default (on)") from `GET /v1/tools/policy`. A phone tool is the
/// exception on the other side: a project can only turn it off, never on, because
/// `tool.invoke` carries no project and the phone vetoes against its global toggle.
public enum ToolOverrideState: Sendable, Equatable, CaseIterable {
    /// The project holds no override for this tool.
    case inherit
    /// The project enables the tool for its chats.
    case enabled
    /// The project disables the tool for its chats.
    case disabled

    /// The override map value this state stores, or nil when the key is absent.
    var storedValue: Bool? {
        switch self {
        case .inherit: nil
        case .enabled: true
        case .disabled: false
        }
    }

    /// The state one override map entry (or its absence) means.
    static func from(_ stored: Bool?) -> ToolOverrideState {
        switch stored {
        case nil: .inherit
        case true?: .enabled
        case false?: .disabled
        }
    }

    /// The label shown on the picker segment for this state, before the server has said
    /// what Default resolves to.
    public var label: String {
        label(defaultEffective: nil)
    }

    /// The label for this state.
    ///
    /// - Parameter defaultEffective: What the account-wide scope decides for the tool,
    ///   or nil when unknown. Only the Default state uses it.
    public func label(defaultEffective: Bool?) -> String {
        switch self {
        case .inherit:
            switch defaultEffective {
            case nil: "Default"
            case true?: "Default (on)"
            case false?: "Default (off)"
            }
        case .enabled: "On"
        case .disabled: "Off"
        }
    }

    /// The states a project may hold for a tool run by the given executor.
    ///
    /// - Parameter executor: `phone` or `mac`, as the registry reports it.
    public static func options(forExecutor executor: String) -> [ToolOverrideState] {
        executor == "phone" ? [.inherit, .disabled] : allCases
    }
}
