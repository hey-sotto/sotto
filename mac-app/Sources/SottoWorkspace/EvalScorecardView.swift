// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import OrchestratorClient
import SottoDesign
import SwiftUI

/// How one task's pass rate reads: the color and the one-word band a human
/// scans the scorecard for.
///
/// A pure mapping, kept apart from the view for the same reason `ModelListRow` and
/// `ModelDownloadRow` keep theirs pure: the thresholds are a decision worth pinning in
/// a test, not something to leave folded into a `Text` call.
public struct EvalScorePresentation: Equatable, Sendable {
    /// The color the rate renders in.
    public let color: Color
    /// The one-word band: "strong", "fair", or "weak".
    public let label: String

    /// Derives the presentation for a pass rate.
    ///
    /// - Parameter rate: The pass rate, 0...1.
    /// - Returns: The color/label pair for that rate.
    public static func `for`(rate: Double) -> EvalScorePresentation {
        if rate >= 0.99 {
            EvalScorePresentation(color: SottoColor.teal, label: "strong")
        } else if rate >= 0.85 {
            EvalScorePresentation(color: SottoColor.amber, label: "fair")
        } else {
            EvalScorePresentation(color: SottoColor.peach, label: "weak")
        }
    }
}

/// The tint a model's verdict renders in, shared by every surface that shows one.
///
/// Only the code is read here; the sentence is the server's `summary`, shown as sent.
/// A code this build does not know, or no verdict at all, reads muted rather than
/// borrowing a color that claims something the server never said.
public enum VerdictTint {
    /// The color for a verdict code.
    ///
    /// - Parameter code: The verdict code, or nil when the model has no evaluation.
    /// - Returns: Teal for a fit model, amber for a weaker one, coral for one that is
    ///   not fit, and slate for no verdict.
    public static func color(for code: String?) -> Color {
        switch code {
        case "recommended", "comparable", "above":
            SottoColor.teal
        case "weaker":
            SottoColor.amber
        case "not_fit_safety", "not_fit_latency":
            SottoColor.peach
        default:
            SottoColor.slate
        }
    }
}

/// The scorecard: the report's verdict, then what each dimension's tasks scored.
///
/// Rendered both from a packaged reference baseline (`PackagedBaselines`) and from a
/// fresh run this Mac just scored; the two differ only in `report.latencyAuthoritative`
/// and the badge the caller wraps this in, not in how the numbers are drawn.
struct EvalScorecardView: View {
    let report: EvalReport

    var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            if let verdict = report.verdict {
                Text(verdict.summary)
                    .font(SottoFont.body(size: 12, weight: .semibold))
                    .foregroundStyle(VerdictTint.color(for: verdict.code))
                    .fixedSize(horizontal: false, vertical: true)
            }
            dimensionsBlock
            if !report.latencyAuthoritative {
                Text("Reference-host latency; run a local evaluation for your numbers.")
                    .font(SottoFont.body(size: 11))
                    .foregroundStyle(SottoColor.slate)
                    .fixedSize(horizontal: false, vertical: true)
            }
        }
    }

    private var dimensionsBlock: some View {
        VStack(alignment: .leading, spacing: 8) {
            ForEach(report.dimensions, id: \.dimension) { dimension in
                ForEach(dimension.tasks, id: \.taskID) { task in
                    taskRow(dimension: dimension.dimension, task: task)
                }
            }
        }
    }

    private func taskRow(dimension: String, task: EvalTaskResult) -> some View {
        let presentation = EvalScorePresentation.for(rate: task.stats.rate)
        return LabeledContent {
            HStack(spacing: 6) {
                Text("\(Int((task.stats.rate * 100).rounded()))%")
                    .foregroundStyle(presentation.color)
                Text(presentation.label)
                    .foregroundStyle(SottoColor.slate)
                if let ttft = task.latencyP50?.firstContentMs {
                    Text("\(Int(ttft.rounded())) ms TTFT")
                        .foregroundStyle(SottoColor.slate)
                }
            }
            .font(SottoFont.body(size: 12))
            .monospacedDigit()
        } label: {
            Text("\(dimension) / \(task.taskID)")
                .font(SottoFont.body(size: 12))
                .foregroundStyle(SottoColor.mint)
        }
    }
}
