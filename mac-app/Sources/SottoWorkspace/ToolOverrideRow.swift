// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import OrchestratorClient
import SottoDesign
import SwiftUI

/// One tool in the per-project override editor: what it is, how risky, and the project's
/// three-way say over it.
struct ToolOverrideRow: View {
    let tool: ToolCatalogEntry
    let state: ToolOverrideState
    let isBusy: Bool
    let onChange: (ToolOverrideState) -> Void

    var body: some View {
        HStack(alignment: .top, spacing: 10) {
            Circle()
                .fill(ToolOverrideRow.riskTint(tool.risk))
                .frame(width: 7, height: 7)
                .padding(.top, 5)
                .accessibilityLabel("\(ToolOverrideRow.riskLabel(tool.risk)) risk")
            VStack(alignment: .leading, spacing: 2) {
                Text(tool.displayName)
                    .font(SottoFont.body(size: 12, weight: .semibold))
                    .foregroundStyle(SottoColor.mint)
                Text(tool.description)
                    .font(SottoFont.body(size: 11))
                    .foregroundStyle(SottoColor.slate)
                    .fixedSize(horizontal: false, vertical: true)
            }
            Spacer(minLength: 8)
            Picker(
                tool.displayName,
                selection: Binding(get: { state }, set: onChange)
            ) {
                ForEach(ToolOverrideState.allCases, id: \.self) { option in
                    Text(option.label).tag(option)
                }
            }
            .pickerStyle(.segmented)
            .labelsHidden()
            .frame(width: 190)
            .disabled(isBusy)
        }
        .padding(.vertical, 6)
    }

    /// The design's three risk dots (`docs/specs/tools.md` section 5): teal, amber, coral.
    ///
    /// An unrecognized tier reads as the most cautious thing this build can honestly say,
    /// because a tier it has never heard of is not evidence that the tool is harmless.
    static func riskTint(_ risk: ToolRisk) -> Color {
        switch risk {
        case .low: SottoColor.teal
        case .medium: SottoColor.amber
        case .high, .unknown: SottoColor.peach
        }
    }

    /// The spoken form of the risk dot, for VoiceOver.
    static func riskLabel(_ risk: ToolRisk) -> String {
        switch risk {
        case .low: "Low"
        case .medium: "Medium"
        case .high: "High"
        case .unknown: "Unrecognized"
        }
    }
}
