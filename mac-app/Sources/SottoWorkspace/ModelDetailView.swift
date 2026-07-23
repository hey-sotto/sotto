// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import Foundation
import OrchestratorClient
import SottoDesign
import SwiftUI

/// The right half of the Models pane: what the open model is, and the one decision
/// this surface exists to make (does every turn run on it).
struct ModelDetailView: View {
    @ObservedObject var model: ModelsModel

    var body: some View {
        VStack(spacing: 0) {
            if let selected = model.selectedModel {
                ScrollView {
                    VStack(alignment: .leading, spacing: 22) {
                        header(selected)
                        activeSection(selected)
                        factsSection(selected)
                    }
                    .padding(24)
                    .frame(maxWidth: .infinity, alignment: .leading)
                }
            } else {
                SectionPlaceholder(
                    systemImage: "cpu",
                    title: "No model open",
                    blurb: "Pick which model the brain runs, and download another."
                )
            }
            if let message = model.errorMessage {
                errorBanner(message)
            }
        }
    }

    private func header(_ installed: InstalledModel) -> some View {
        HStack(alignment: .firstTextBaseline) {
            Text(installed.name)
                .font(SottoFont.heading(size: 20))
                .foregroundStyle(SottoColor.mint)
                .sottoHeading()
            Spacer()
            Text(ModelListRow.residencyLabel(model.resident(installed.name)))
                .font(SottoFont.body(size: 11))
                .foregroundStyle(SottoColor.slate)
        }
    }

    private func activeSection(_ installed: InstalledModel) -> some View {
        let isActive = model.active == installed.name
        return VStack(alignment: .leading, spacing: 8) {
            sectionTitle("The active model")
            // Says what picking one actually does, both halves: it overrides the tier
            // routing for every turn and it pins the model resident (api.md 6.1).
            Text(
                isActive
                    ? "Every turn runs on this model, and it stays loaded so no turn waits for it."
                    : "Picking this runs every turn on it and keeps it loaded, "
                    + "instead of routing between the fast and quality tiers."
            )
            .font(SottoFont.body(size: 11))
            .foregroundStyle(SottoColor.slate)
            .fixedSize(horizontal: false, vertical: true)
            HStack(spacing: 10) {
                Button(isActive ? "Active" : "Use this model") {
                    Task { await model.use(installed.name) }
                }
                .buttonStyle(.borderedProminent)
                .tint(SottoColor.amber)
                .disabled(isActive || model.phase == .switching)
                if isActive {
                    Button("Go back to tier routing") {
                        Task { await model.useTierRouting() }
                    }
                    .buttonStyle(.plain)
                    .font(SottoFont.body(size: 12))
                    .foregroundStyle(SottoColor.amber)
                    .disabled(model.phase == .switching)
                }
            }
        }
    }

    private func factsSection(_ installed: InstalledModel) -> some View {
        VStack(alignment: .leading, spacing: 8) {
            sectionTitle("On disk")
            fact("Size", ModelListRow.sizeLabel(installed.size) ?? "Not reported")
            if let installedAt = ModelDetailView.installDate(installed.modifiedAt) {
                LabeledContent {
                    Text(installedAt, style: .date)
                        .font(SottoFont.body(size: 12))
                        .foregroundStyle(SottoColor.mint)
                } label: {
                    Text("Last changed")
                        .font(SottoFont.body(size: 12))
                        .foregroundStyle(SottoColor.slate)
                }
            }
        }
    }

    private func fact(_ label: String, _ value: String) -> some View {
        LabeledContent {
            Text(value)
                .font(SottoFont.body(size: 12))
                .foregroundStyle(SottoColor.mint)
        } label: {
            Text(label)
                .font(SottoFont.body(size: 12))
                .foregroundStyle(SottoColor.slate)
        }
    }

    private func sectionTitle(_ text: String) -> some View {
        Text(text)
            .font(SottoFont.heading(size: 13))
            .foregroundStyle(SottoColor.amber)
            .sottoHeading()
    }

    private func errorBanner(_ message: String) -> some View {
        HStack(alignment: .top, spacing: 8) {
            Image(systemName: "exclamationmark.triangle.fill")
                .foregroundStyle(SottoColor.peach)
            Text(message)
                .font(SottoFont.body(size: 12))
                .foregroundStyle(SottoColor.mint)
                .fixedSize(horizontal: false, vertical: true)
            Spacer(minLength: 0)
        }
        .padding(.horizontal, 24)
        .padding(.vertical, 10)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(SottoColor.peach.opacity(0.12))
    }

    /// Parses the timestamp the backend stamps a model with.
    ///
    /// Parsed rather than shown raw so the view can render it in the human's own
    /// locale and time zone. Two shapes have to work: the plain `Z` form and Ollama's
    /// own, which carries nanosecond precision and a numeric offset that
    /// `withFractionalSeconds` (three digits) will not take, so an over-precise
    /// fraction is trimmed and re-parsed rather than thrown away.
    ///
    /// - Parameter text: The timestamp as the backend rendered it, if any.
    /// - Returns: The parsed instant, or nil when there is nothing readable.
    static func installDate(_ text: String?) -> Date? {
        guard let text, !text.isEmpty else {
            return nil
        }
        let fractional = ISO8601DateFormatter()
        fractional.formatOptions = [.withInternetDateTime, .withFractionalSeconds]
        if let date = fractional.date(from: text) {
            return date
        }
        let plain = ISO8601DateFormatter()
        plain.formatOptions = [.withInternetDateTime]
        if let date = plain.date(from: text) {
            return date
        }
        guard let dot = text.firstIndex(of: "."),
              let offset = text[dot...].firstIndex(where: { "Z+-".contains($0) })
        else {
            return nil
        }
        let trimmed = String(text[text.startIndex ..< dot]) + String(text[offset...])
        return plain.date(from: trimmed)
    }
}
