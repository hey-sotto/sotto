// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import OrchestratorClient
import SottoDesign
import SwiftUI

/// How one dimension/tier pass rate reads: the color and the one-word band a human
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

/// How one fitness verdict reads: a fired verdict is pass or fail, and a verdict that
/// never fired (its precondition did not apply to this run) is neither.
public struct EvalVerdictPresentation: Equatable, Sendable {
    /// The badge color.
    public let color: Color
    /// The badge label.
    public let label: String

    /// Derives the presentation for a verdict.
    ///
    /// - Parameter verdict: The verdict as the backend reported it.
    public init(for verdict: EvalVerdict) {
        // `passed` is nil only when `fired` is false, by contract, so a fired verdict
        // with a nil `passed` should not happen. But treating that combination as a
        // fired failure ("Failed", coral) would be actively misleading: it reads as a
        // real failed check rather than a data shape the backend never promised. Fall
        // back to the same neutral "Not applicable" a not-fired verdict gets, and
        // reserve "Failed" for a verdict that both fired and explicitly failed.
        switch (verdict.fired, verdict.passed) {
        case (false, _), (true, nil):
            color = SottoColor.slate
            label = "Not applicable"
        case (true, true):
            color = SottoColor.teal
            label = "Passed"
        case (true, false):
            color = SottoColor.peach
            label = "Failed"
        }
    }
}

/// The scorecard: what a report's dimensions, tiers, and verdicts say about a model.
///
/// Rendered both from a packaged reference baseline (`PackagedBaselines`) and from a
/// fresh run this Mac just scored; the two differ only in `report.latencyAuthoritative`
/// and the badge the caller wraps this in, not in how the numbers are drawn.
struct EvalScorecardView: View {
    let report: EvalReport

    var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            dimensionsBlock
            if !report.verdicts.isEmpty {
                verdictsBlock
            }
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
            Text("\(dimension) / \(task.taskID) (\(task.tier))")
                .font(SottoFont.body(size: 12))
                .foregroundStyle(SottoColor.mint)
        }
    }

    private var verdictsBlock: some View {
        VStack(alignment: .leading, spacing: 6) {
            ForEach(report.verdicts, id: \.name) { verdict in
                let presentation = EvalVerdictPresentation(for: verdict)
                VStack(alignment: .leading, spacing: 2) {
                    HStack(spacing: 6) {
                        Text(verdict.name)
                            .font(SottoFont.body(size: 12, weight: .semibold))
                            .foregroundStyle(SottoColor.mint)
                        Text(presentation.label)
                            .font(SottoFont.body(size: 11, weight: .semibold))
                            .foregroundStyle(presentation.color)
                    }
                    Text(verdict.rationale)
                        .font(SottoFont.body(size: 11))
                        .foregroundStyle(SottoColor.slate)
                        .fixedSize(horizontal: false, vertical: true)
                }
            }
        }
    }
}
