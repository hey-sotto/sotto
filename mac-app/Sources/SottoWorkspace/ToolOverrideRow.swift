// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

import OrchestratorClient
import SottoDesign
import SwiftUI

/// One tool in the per-project override editor: what it is, how risky, and the project's
/// three-way say over it.
struct ToolOverrideRow: View {
    let tool: ToolCatalogEntry
    let state: ToolOverrideState
    let options: [ToolOverrideState]
    let label: (ToolOverrideState) -> String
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
                if tool.executor == "phone" {
                    Text(ToolOverrideRow.phoneToolNote)
                        .font(SottoFont.body(size: 10))
                        .foregroundStyle(SottoColor.slateDim)
                        .fixedSize(horizontal: false, vertical: true)
                }
                if let note = ToolOverrideRow.unavailableNote(tool) {
                    Text(note)
                        .font(SottoFont.body(size: 10))
                        .foregroundStyle(SottoColor.slateDim)
                        .fixedSize(horizontal: false, vertical: true)
                }
            }
            Spacer(minLength: 8)
            Picker(
                tool.displayName,
                selection: Binding(get: { state }, set: onChange)
            ) {
                ForEach(options, id: \.self) { option in
                    Text(label(option)).tag(option)
                }
            }
            .pickerStyle(.segmented)
            .labelsHidden()
            .frame(width: 230)
            .disabled(isBusy)
        }
        .padding(.vertical, 6)
    }

    /// The line under a phone tool's row: why it has no On segment.
    static let phoneToolNote = "Phone tools follow the phone's setting; a project can only turn them off."

    /// The line under a tool this Mac cannot run right now, or nil when it can.
    static func unavailableNote(_ tool: ToolCatalogEntry) -> String? {
        switch tool.unavailableReason {
        case nil: nil
        case "no_search_backend":
            "Off on this Mac until a SearXNG URL is set in Settings and the orchestrator restarts."
        default: "Not available on this Mac right now."
        }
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
