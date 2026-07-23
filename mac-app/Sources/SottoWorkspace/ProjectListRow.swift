// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import Foundation
import OrchestratorClient
import SottoDesign
import SwiftUI

/// One row of the project list: the name over a one-line summary of what it carries.
struct ProjectListRow: View {
    let project: Project
    let isSelected: Bool

    var body: some View {
        VStack(alignment: .leading, spacing: 2) {
            Text(project.name)
                .font(SottoFont.body(size: 13, weight: isSelected ? .semibold : .regular))
                .foregroundStyle(SottoColor.mint)
                .lineLimit(1)
            Text(ProjectListRow.summary(project))
                .font(SottoFont.body(size: 11))
                .foregroundStyle(SottoColor.slate)
                .lineLimit(1)
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }

    /// The subtitle: what this project actually changes, not when it was made.
    ///
    /// A project's whole point is the instructions and the tool overrides it applies, so
    /// the row says which of those are set. A date would be true and useless: the list is
    /// already ordered by it.
    static func summary(_ project: Project) -> String {
        var parts: [String] = []
        let instructions = project.instructions?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
        if !instructions.isEmpty {
            parts.append("Instructions")
        }
        let overrides = project.toolOverrides.count
        if overrides > 0 {
            parts.append(overrides == 1 ? "1 tool override" : "\(overrides) tool overrides")
        }
        return parts.isEmpty ? "No instructions or overrides" : parts.joined(separator: ", ")
    }
}
