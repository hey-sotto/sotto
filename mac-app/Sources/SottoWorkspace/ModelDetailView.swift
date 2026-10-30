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
    let baselines: PackagedBaselines

    init(model: ModelsModel, baselines: PackagedBaselines = PackagedBaselines()) {
        self.model = model
        self.baselines = baselines
    }

    var body: some View {
        VStack(spacing: 0) {
            if let selected = model.selectedRow {
                ScrollView {
                    VStack(alignment: .leading, spacing: 22) {
                        header(selected)
                        if let installed = selected.installed {
                            activeSection(installed)
                            evalSection(selected, installed: installed)
                            factsSection(installed)
                        } else {
                            downloadSection(selected)
                            notInstalledEvalSection(selected)
                        }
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

    private func header(_ row: ModelRow) -> some View {
        HStack(alignment: .firstTextBaseline, spacing: 8) {
            Text(row.tag)
                .font(SottoFont.heading(size: 20))
                .foregroundStyle(SottoColor.mint)
                .sottoHeading()
            ModelBadges(row: row)
            Spacer()
            if row.installed != nil {
                Text(ModelListRow.residencyLabel(model.resident(row.tag)))
                    .font(SottoFont.body(size: 11))
                    .foregroundStyle(SottoColor.slate)
            }
        }
    }

    private func activeSection(_ installed: InstalledModel) -> some View {
        let isActive = model.active == installed.name
        return VStack(alignment: .leading, spacing: 8) {
            sectionTitle("The model in use")
            // Says what picking one actually does: every turn runs on it, and it is
            // pinned resident so no turn waits for a load (api.md 6.1).
            Text(
                isActive
                    ? "Every turn runs on this model, and it stays loaded so no turn waits for it."
                    : "Picking this runs every turn on it and keeps it loaded."
            )
            .font(SottoFont.body(size: 11))
            .foregroundStyle(SottoColor.slate)
            .fixedSize(horizontal: false, vertical: true)
            if isActive {
                // A statement, not a disabled button: there is nothing to press.
                Text("In use")
                    .font(SottoFont.body(size: 12, weight: .semibold))
                    .foregroundStyle(SottoColor.amber)
            } else {
                Button("Use this model") {
                    Task { await model.use(installed.name) }
                }
                .buttonStyle(.borderedProminent)
                .tint(SottoColor.amber)
                .disabled(model.phase == .switching)
            }
        }
    }

    /// The recommended model is listed even when it is not on this Mac, so the detail
    /// offers the download that makes it usable.
    private func downloadSection(_ row: ModelRow) -> some View {
        VStack(alignment: .leading, spacing: 8) {
            sectionTitle("Not installed")
            Text("Download it to this Mac before Sotto can use it.")
                .font(SottoFont.body(size: 11))
                .foregroundStyle(SottoColor.slate)
                .fixedSize(horizontal: false, vertical: true)
            Button("Download") {
                model.startDownload(row.tag)
            }
            .buttonStyle(.borderedProminent)
            .tint(SottoColor.amber)
            .disabled(model.download?.isRunning == true)
        }
    }

    /// The evaluation of a model that is not installed: the packaged reference report
    /// when one ships, which carries its own verdict, else `Not evaluated`. There is no
    /// `Evaluate` here, since a run needs the model on disk.
    private func notInstalledEvalSection(_ row: ModelRow) -> some View {
        VStack(alignment: .leading, spacing: 8) {
            sectionTitle("Evaluation")
            if let baseline = baselines.baseline(forTag: row.tag) {
                EvalScorecardView(report: baseline)
            } else {
                // Not `verdictLine`: that reads "Not installed" here, which the section
                // above already says.
                Text(row.evaluation?.summary ?? "Not evaluated")
                    .font(SottoFont.body(size: 12, weight: .semibold))
                    .foregroundStyle(VerdictPresentation.tint(for: row.evaluation?.verdict))
                    .fixedSize(horizontal: false, vertical: true)
            }
        }
    }

    private func evalSection(_ row: ModelRow, installed: InstalledModel) -> some View {
        VStack(alignment: .leading, spacing: 10) {
            sectionTitle("Evaluation")
            if let eval = model.eval, eval.tag == installed.name {
                evalProgressRow(eval)
            } else {
                // The server's sentence first: it is what the reference evaluation (or
                // this Mac's own run) found, and the scorecard below is the evidence.
                verdictLine(row)
                if let baseline = baselines.baseline(forTag: installed.name) {
                    EvalScorecardView(report: baseline, showsVerdict: false)
                    evaluateButton("Evaluate on this Mac", tag: installed.name, prominent: false)
                } else if row.evaluation != nil {
                    evaluateButton("Evaluate on this Mac", tag: installed.name, prominent: false)
                } else {
                    evaluateButton("Evaluate this model", tag: installed.name, prominent: true)
                }
            }
        }
    }

    /// The row's verdict line: the server's `summary` as sent, or `Not evaluated`.
    private func verdictLine(_ row: ModelRow) -> some View {
        Text(row.verdictLine)
            .font(SottoFont.body(size: 12, weight: .semibold))
            .foregroundStyle(VerdictPresentation.tint(for: row.evaluation?.verdict))
            .fixedSize(horizontal: false, vertical: true)
    }

    @ViewBuilder private func evaluateButton(_ title: String, tag: String, prominent: Bool) -> some View {
        if prominent {
            Button(title) { model.startEval(tag) }
                .buttonStyle(.bordered)
                .tint(SottoColor.amber)
        } else {
            Button(title) { model.startEval(tag) }
                .buttonStyle(.plain)
                .font(SottoFont.body(size: 11))
                .foregroundStyle(SottoColor.amber)
        }
    }

    /// The eval run row for the open model, mirroring `ModelDownloadRow`: a running
    /// state draws a progress bar, a terminal state draws its result and a dismiss.
    @ViewBuilder private func evalProgressRow(_ eval: ModelEval) -> some View {
        switch eval.state {
        case .running:
            VStack(alignment: .leading, spacing: 6) {
                HStack {
                    Text(eval.label)
                        .font(SottoFont.body(size: 11))
                        .foregroundStyle(SottoColor.slate)
                    Spacer(minLength: 0)
                    Button("Stop") { model.cancelEval() }
                        .buttonStyle(.plain)
                        .font(SottoFont.body(size: 11))
                        .foregroundStyle(SottoColor.peach)
                }
                ProgressView(value: eval.fraction, total: 1)
                    .progressViewStyle(.linear)
                    .tint(SottoColor.amber)
            }
        case let .finished(report):
            VStack(alignment: .leading, spacing: 8) {
                EvalScorecardView(report: report)
                Button("Dismiss") { model.dismissEval() }
                    .buttonStyle(.plain)
                    .font(SottoFont.body(size: 11))
                    .foregroundStyle(SottoColor.amber)
            }
        case let .failed(message):
            VStack(alignment: .leading, spacing: 8) {
                Text(message)
                    .font(SottoFont.body(size: 12))
                    .foregroundStyle(SottoColor.peach)
                Button("Dismiss") { model.dismissEval() }
                    .buttonStyle(.plain)
                    .font(SottoFont.body(size: 11))
                    .foregroundStyle(SottoColor.amber)
            }
        case .cancelled:
            VStack(alignment: .leading, spacing: 8) {
                Text("Stopped")
                    .font(SottoFont.body(size: 12))
                    .foregroundStyle(SottoColor.slate)
                Button("Dismiss") { model.dismissEval() }
                    .buttonStyle(.plain)
                    .font(SottoFont.body(size: 11))
                    .foregroundStyle(SottoColor.amber)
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
}

extension ModelDetailView {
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
