// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import Foundation
import OrchestratorClient
import SottoDesign
import SwiftUI

/// One row of the model list: the tag and its badges, then the server's verdict line,
/// then the two facts that decide whether a turn is fast: whether it is the model every
/// turn runs on, and whether it is warm.
///
/// Size is on the same line as residency rather than in a corner, because on a 48GB box
/// the question "will this fit next to the speech stack" is asked as often as "is it
/// good". A row for the recommended model that is not on this Mac has neither fact, and
/// carries the `Download` button instead.
struct ModelListRow: View {
    let row: ModelRow
    let resident: ResidentModel?
    let isSelected: Bool
    /// Whether a download is already running, which disables this row's `Download`.
    let isDownloading: Bool
    /// Starts downloading this row's model.
    let onDownload: () -> Void

    var body: some View {
        VStack(alignment: .leading, spacing: 3) {
            HStack(alignment: .firstTextBaseline, spacing: 6) {
                Text(row.tag)
                    .font(SottoFont.body(size: 12, weight: isSelected ? .semibold : .regular))
                    .foregroundStyle(SottoColor.mint)
                    .lineLimit(1)
                ModelBadges(row: row)
            }
            Text(row.verdictLine)
                .font(SottoFont.body(size: 10))
                .foregroundStyle(VerdictPresentation.tint(for: row.evaluation?.verdict))
                .lineLimit(1)
            if let installed = row.installed {
                HStack(spacing: 6) {
                    Circle()
                        .fill(ModelListRow.stateTint(isActive: row.isInUse, isResident: resident != nil))
                        .frame(width: 6, height: 6)
                    Text(ModelListRow.residencyLabel(resident))
                        .font(SottoFont.body(size: 10))
                        .foregroundStyle(SottoColor.slate)
                        .lineLimit(1)
                    if let size = ModelListRow.sizeLabel(installed.size) {
                        Text("·")
                            .font(SottoFont.body(size: 10))
                            .foregroundStyle(SottoColor.slateDim)
                        Text(size)
                            .font(SottoFont.body(size: 10))
                            .foregroundStyle(SottoColor.slate)
                    }
                }
            } else {
                Button("Download", action: onDownload)
                    .buttonStyle(.bordered)
                    .controlSize(.small)
                    .tint(SottoColor.amber)
                    .disabled(isDownloading)
                    .padding(.top, 2)
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }

    /// A byte count in the unit model weights are quoted in, or nil when unreported.
    ///
    /// Decimal units, matching how the backend and every model card quote a size, and
    /// nil rather than "0 B" for an absent count: the backend omits the field for some
    /// entries, and a zero would read as a broken model rather than an unreported one.
    ///
    /// - Parameter bytes: The size the backend reported, if any.
    /// - Returns: The rendered size, or nil when there is nothing to render.
    static func sizeLabel(_ bytes: Int64?) -> String? {
        guard let bytes, bytes > 0 else {
            return nil
        }
        let units = ["B", "KB", "MB", "GB", "TB"]
        var value = Double(bytes)
        var unit = 0
        while value >= 1000, unit < units.count - 1 {
            value /= 1000
            unit += 1
        }
        guard unit > 0 else {
            return "\(bytes) B"
        }
        // No locale: the decimal separator must not move under a formatter's idea of
        // the region, because these strings are asserted on in the gate.
        return String(format: "%.1f %@", value, units[unit])
    }

    /// Whether the model is warm, and how much memory it is holding to stay that way.
    ///
    /// Stated plainly because it is the latency fact: a turn against a loaded model
    /// skips the cold load, which is the whole point of pinning one.
    ///
    /// - Parameter resident: The resident entry, or nil when the model is not loaded.
    /// - Returns: The residency line for the row.
    static func residencyLabel(_ resident: ResidentModel?) -> String {
        guard let resident else {
            return "Not loaded"
        }
        guard let size = sizeLabel(resident.sizeVRAM) else {
            return "Loaded"
        }
        return "Loaded, \(size) in memory"
    }

    /// The dot color: amber for the model every turn runs on, teal (the connected/safe
    /// secondary) for one that is merely warm, dim for the rest.
    static func stateTint(isActive: Bool, isResident: Bool) -> Color {
        if isActive {
            return SottoColor.amber
        }
        return isResident ? SottoColor.teal : SottoColor.slateDim
    }
}

/// The `Recommended` and `In use` badges, shared by the list row and the detail header
/// so the two cannot word them differently.
struct ModelBadges: View {
    let row: ModelRow

    var body: some View {
        HStack(spacing: 4) {
            if row.isRecommended {
                badge("Recommended", color: SottoColor.teal)
            }
            if row.isInUse {
                badge("In use", color: SottoColor.amber)
            }
        }
        // One stop for VoiceOver, not one per badge.
        .accessibilityElement(children: .ignore)
        .accessibilityLabel(ModelBadges.spokenLabel(row) ?? "")
        .accessibilityHidden(ModelBadges.spokenLabel(row) == nil)
    }

    /// The badges as one spoken phrase, or nil when the row carries none.
    static func spokenLabel(_ row: ModelRow) -> String? {
        let words = [row.isRecommended ? "Recommended" : nil, row.isInUse ? "In use" : nil].compactMap(\.self)
        return words.isEmpty ? nil : words.joined(separator: ", ")
    }

    private func badge(_ text: String, color: Color) -> some View {
        Text(text)
            .font(SottoFont.body(size: 9, weight: .semibold))
            .foregroundStyle(color)
            .padding(.horizontal, 5)
            .padding(.vertical, 1)
            .background(
                RoundedRectangle(cornerRadius: 4, style: .continuous)
                    .fill(color.opacity(0.16))
            )
    }
}
