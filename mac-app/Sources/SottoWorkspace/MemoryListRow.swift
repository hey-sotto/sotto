// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import Foundation
import OrchestratorClient
import SottoDesign
import SwiftUI

/// One row of the memory list: the fact itself over where it is visible and how often it
/// has actually been recalled.
///
/// The content leads because that is what the human is scanning for. The scope is the
/// second line rather than a corner badge: it is the load-bearing property of a memory
/// (`docs/specs/memory.md` section 2), and "which chats can see this" is exactly the
/// question a browsing pass is asking.
struct MemoryListRow: View {
    let memory: Memory
    let isSelected: Bool
    /// Resolves a project id to its name, or nil when this build cannot.
    let projectName: (String) -> String?

    var body: some View {
        VStack(alignment: .leading, spacing: 3) {
            HStack(alignment: .top, spacing: 6) {
                if memory.pinned {
                    Image(systemName: "pin.fill")
                        .font(.system(size: 9))
                        .foregroundStyle(SottoColor.amber)
                        .padding(.top, 2)
                        .accessibilityLabel("Pinned")
                }
                Text(memory.content)
                    .font(SottoFont.body(size: 12, weight: isSelected ? .semibold : .regular))
                    .foregroundStyle(SottoColor.mint)
                    .lineLimit(2)
                    .multilineTextAlignment(.leading)
            }
            HStack(spacing: 6) {
                Circle()
                    .fill(MemoryListRow.scopeTint(memory.scope))
                    .frame(width: 6, height: 6)
                Text(MemoryListRow.scopeLabel(memory, projectName: projectName))
                    .font(SottoFont.body(size: 10))
                    .foregroundStyle(SottoColor.slate)
                    .lineLimit(1)
                Text("·")
                    .font(SottoFont.body(size: 10))
                    .foregroundStyle(SottoColor.slateDim)
                Text(MemoryListRow.usageSummary(memory))
                    .font(SottoFont.body(size: 10))
                    .foregroundStyle(SottoColor.slate)
                    .lineLimit(1)
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }

    /// Where this memory is visible, in words.
    ///
    /// A project memory is named by its project, because "Work" is the thing the human
    /// reasons about; the id would be true and unreadable. A project that no longer
    /// resolves is called out rather than shown raw: such a row is reachable (the project
    /// cascade is not atomic across the two stores, `docs/specs/data-and-rest.md` section
    /// 4.12) and this pane is where it gets forgotten.
    ///
    /// - Parameters:
    ///   - memory: The memory to describe.
    ///   - projectName: Resolves a project id to its name, or nil when unknown.
    /// - Returns: The scope line for the row.
    static func scopeLabel(_ memory: Memory, projectName: (String) -> String?) -> String {
        guard memory.scope == .project, let projectID = memory.projectID else {
            return "Everywhere"
        }
        return projectName(projectID) ?? "A deleted project"
    }

    /// How often this memory has actually been injected into a turn.
    ///
    /// The count is the honest measure of whether a memory is earning its place, and it
    /// is what retention ranks on (memory.md section 3), so the browsing surface shows
    /// the same number rather than a friendlier proxy.
    static func usageSummary(_ memory: Memory) -> String {
        switch memory.useCount {
        case 0: "Never recalled"
        case 1: "Recalled once"
        default: "Recalled \(memory.useCount) times"
        }
    }

    /// The dot color for a scope: amber for the memories that follow every chat around,
    /// teal (the connected/safe secondary) for the ones walled into one project.
    static func scopeTint(_ scope: MemoryScope) -> Color {
        switch scope {
        case .global: SottoColor.amber
        case .project: SottoColor.teal
        }
    }
}
