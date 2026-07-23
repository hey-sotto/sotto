// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

/// What a project's `tool_overrides` map says about one tool.
///
/// Three states, not a checkbox, because the map has three: a tool can be absent from
/// it, present and true, or present and false. Removing a key is the only way back to
/// the map a fresh project has, and a two-state toggle could not express it.
///
/// **What "default" means today.** `docs/specs/tools.md` section 4.2 defines
/// enablement as narrowest-scope-first over the `tool_policy` table (chat beats
/// project beats global), which would make an absent override mean "let the broader
/// scope decide". The live agent loop does not do that yet: it calls
/// `resolve_tools(project.tool_overrides)`, which reads `overrides.get(name, False)`,
/// so an absent override is **off**. The label and the pane's copy say off, not
/// "inherit", rather than promising a layering that is not on the hot path. When the
/// `tool_policy` resolution lands in the loop, the wording is what changes, not these
/// three states.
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

    /// The label shown on the picker segment for this state.
    public var label: String {
        switch self {
        case .inherit: "Default"
        case .enabled: "On"
        case .disabled: "Off"
        }
    }
}
