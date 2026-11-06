// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import Foundation
import OrchestratorClient

/// Which projects the workspace shows as projects (`docs/specs/data-and-rest.md` 3.1).
///
/// The implicit default project is "no project" to the owner. So is a leftover copy of
/// it: an orchestrator from before the default was reused across restarts minted a new
/// project named `default` on each start, and those copies are still in older stores.
/// Neither is ever listed as a project (the Projects pane, a chat's move menu, the
/// Memory scope pickers), and a chat in either counts as one outside any project. A move
/// out of a project still names only the real default (`isDefault`).
public extension Project {
    /// The name the orchestrator gives the default project (`main.DEFAULT_PROJECT_NAME`).
    ///
    /// The orchestrator treats every project with this name as a default candidate and
    /// adopts the oldest, so the workspace never lets the owner give a project this name.
    static let defaultProjectName = "default"

    /// Whether this is a leftover copy of the default project: named exactly `default`
    /// (trimmed, case-sensitive), with no instructions, and not flagged `is_default`.
    ///
    /// A project the owner named `default` and gave instructions is not one: it says
    /// something no copy of the default would.
    var isLeftoverDefault: Bool {
        guard !isDefault, Self.isReservedName(name) else {
            return false
        }
        return instructions?.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty ?? true
    }

    /// Whether the workspace shows this as a project: neither the default project nor a
    /// leftover copy of it.
    var isShownAsProject: Bool {
        !isDefault && !isLeftoverDefault
    }

    /// Whether a name is the default project's, which no project the owner names may take.
    static func isReservedName(_ name: String) -> Bool {
        name.trimmingCharacters(in: .whitespacesAndNewlines) == defaultProjectName
    }
}
