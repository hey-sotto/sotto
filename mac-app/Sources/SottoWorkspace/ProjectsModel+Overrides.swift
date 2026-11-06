// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import Foundation
import OrchestratorClient

/// The open project's per-project tool overrides (`docs/specs/tools.md` section 4.2,
/// `docs/specs/data-and-rest.md` section 4.11).
public extension ProjectsModel {
    /// What the open project says about one tool.
    ///
    /// A phone tool stored as on reads as Default: the loop ignores a project-scope
    /// "on" for it (tools.md 4.2), so showing "On" would promise what does not happen.
    func overrideState(for tool: String) -> ToolOverrideState {
        let stored = selectedProject?.toolOverrides[tool]
        if stored == true, isPhoneTool(tool) {
            return .inherit
        }
        return ToolOverrideState.from(stored)
    }

    /// The segments the editor offers for one tool: a phone tool can only be left at
    /// Default or turned off for a project.
    func options(for tool: ToolCatalogEntry) -> [ToolOverrideState] {
        ToolOverrideState.options(forExecutor: tool.executor)
    }

    /// The label for one segment of one tool's picker. Default carries the account-wide
    /// verdict it resolves to, when the server has said what that is.
    func label(for state: ToolOverrideState, tool: String) -> String {
        state.label(defaultEffective: globalEffective[tool])
    }

    internal func isPhoneTool(_ name: String) -> Bool {
        tools.first { $0.name == name }?.executor == "phone"
    }

    /// Sets, changes, or removes the open project's override for one tool.
    ///
    /// The whole map goes over the wire, rebuilt from the open project: the endpoint
    /// replaces rather than merges, which is the only way `inherit` (drop the key) can
    /// be expressed.
    func setOverride(tool: String, to state: ToolOverrideState) async {
        guard let project = selectedProject else {
            return
        }
        // A phone tool stored as on is dropped from the map: the loop ignores it, the
        // picker shows it as Default so the user cannot clear it, and the server refuses
        // a map that still carries it (`invalid_tool_policy`). Re-sending it would make
        // every edit to such a project fail.
        //
        // A name the catalog does not list (a tool since removed, or a stale key from an
        // older install) is dropped for the same reason: the server answers it
        // `unknown_tool`, so resending it would lock the project out of every edit.
        //
        // Without the catalog there is nothing to check names against, and the endpoint
        // replaces the whole map, so a partial one would silently erase overrides.
        guard !tools.isEmpty else {
            errorMessage = "The tool list could not be read, so overrides cannot be edited yet."
            return
        }
        let catalogNames = Set(tools.map(\.name))
        var overrides = project.toolOverrides.filter { name, enabled in
            catalogNames.contains(name) && !(enabled && isPhoneTool(name))
        }
        if let value = state.storedValue {
            overrides[tool] = value
        } else {
            overrides.removeValue(forKey: tool)
        }
        await apply(ProjectEdit(toolOverrides: overrides), to: project.id)
    }
}
