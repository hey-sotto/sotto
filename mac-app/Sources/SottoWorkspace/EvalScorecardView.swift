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

/// The scorecard: the report's verdict, then what each dimension's tasks scored.
///
/// Rendered both from a packaged reference baseline (`PackagedBaselines`) and from a
/// fresh run this Mac just scored; the two differ only in `report.latencyAuthoritative`
/// and in whether the caller already shows a verdict line, not in how the numbers are
/// drawn.
struct EvalScorecardView: View {
    let report: EvalReport
    /// Whether to lead with the report's own verdict. Off where the caller already
    /// shows the server's verdict line, so one surface never shows two.
    var showsVerdict = true

    var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            if showsVerdict, let verdict = report.verdict {
                Text(verdict.summary)
                    .font(SottoFont.body(size: 12, weight: .semibold))
                    .foregroundStyle(VerdictPresentation.tint(for: verdict.code))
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
