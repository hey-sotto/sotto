// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import Foundation

/// The `POST /v1/eval/run` request body (`docs/plans/2026-08-13-sotto-eval.md` Phase F).
///
/// Mirrors the Python eval CLI's own arguments, so a run kicked off from the mac-app
/// exercises the same suite a `sotto-eval` invocation would.
public struct EvalRunRequest: Sendable, Encodable, Equatable {
    /// The backend tag to evaluate.
    public let model: String
    /// The think modes to run, for example `["off"]`.
    public let think: [String]
    /// Draws per task.
    public let samples: Int
    /// The eval dimensions to run, for example `["single_step", "multi_step"]`.
    ///
    /// Nil omits the `dimensions` key from the encoded body entirely, which is what
    /// asks the server for its own default (the full registry-derived dimension set).
    /// The server's `EvalRunRequest.dimensions` only applies that default when the key
    /// is absent: a present `[]` is read as "run zero dimensions" and scores nothing.
    public let dimensions: [String]?

    /// Creates a request value.
    public init(model: String, think: [String], samples: Int, dimensions: [String]?) {
        self.model = model
        self.think = think
        self.samples = samples
        self.dimensions = dimensions
    }

    private enum CodingKeys: String, CodingKey {
        case model
        case think
        case samples
        case dimensions
    }

    public func encode(to encoder: Encoder) throws {
        var container = encoder.container(keyedBy: CodingKeys.self)
        try container.encode(model, forKey: .model)
        try container.encode(think, forKey: .think)
        try container.encode(samples, forKey: .samples)
        try container.encodeIfPresent(dimensions, forKey: .dimensions)
    }
}

/// One eval cell: a task under one think mode (the Python `CellKey`).
public struct EvalCell: Sendable, Decodable, Equatable {
    /// The eval dimension, for example `single_step`.
    public let dimension: String
    /// The task id within the dimension.
    public let taskID: String
    /// The think mode under test (`on` / `off`).
    public let think: String

    private enum CodingKeys: String, CodingKey {
        case dimension
        case taskID = "task_id"
        case think
    }
}

/// One `POST /v1/eval/run` progress line: one cell's completion tally so far.
public struct EvalProgress: Sendable, Decodable, Equatable {
    /// The line discriminant, always `"progress"`.
    public let type: String
    /// The cell this progress line reports on.
    public let cell: EvalCell
    /// The running pass rate for this cell.
    public let rate: Double
    /// Draws completed for this cell so far.
    public let done: Int
    /// Draws the whole run will complete across every cell.
    public let total: Int

    private enum CodingKeys: String, CodingKey {
        case type
        case cell
        case rate
        case done
        case total
    }
}

/// Per-cell pass-rate statistics with a confidence interval (the Python `Stats`).
public struct EvalStats: Sendable, Decodable, Equatable {
    /// Draws scored.
    public let sampleCount: Int
    /// Draws that passed.
    public let passes: Int
    /// `passes / n`.
    public let rate: Double
    /// Lower bound of the confidence interval.
    public let ciLow: Double
    /// Upper bound of the confidence interval.
    public let ciHigh: Double
    /// Whether the sample is too small (or too wide an interval) to trust.
    public let unstable: Bool

    private enum CodingKeys: String, CodingKey {
        case sampleCount = "n"
        case passes
        case rate
        case ciLow = "ci_low"
        case ciHigh = "ci_high"
        case unstable
    }
}

/// The median of every latency signal a task measured (the Python `LatencyPercentiles`).
///
/// Every field is optional: a task dimension measures only the latency signals that
/// apply to it (a tool-call task has no `first_closed_sentence_ms`, a non-voice task
/// has no `first_content_ms` distinct from `first_token_ms`), so a cell's report
/// carries only what it actually drew.
public struct EvalLatency: Sendable, Decodable, Equatable {
    public let firstTokenMs: Double?
    public let firstContentMs: Double?
    public let reasoningOnsetMs: Double?
    public let firstClosedSentenceMs: Double?
    public let firstToolCallMs: Double?
    public let totalWallMs: Double?
    public let tokensPerSec: Double?

    private enum CodingKeys: String, CodingKey {
        case firstTokenMs = "first_token_ms"
        case firstContentMs = "first_content_ms"
        case reasoningOnsetMs = "reasoning_onset_ms"
        case firstClosedSentenceMs = "first_closed_sentence_ms"
        case firstToolCallMs = "first_tool_call_ms"
        case totalWallMs = "total_wall_ms"
        case tokensPerSec = "tokens_per_sec"
    }
}

/// One task's scored result within a dimension (the Python `TaskResult`).
public struct EvalTaskResult: Sendable, Decodable, Equatable {
    public let dimension: String
    public let taskID: String
    public let think: String
    public let stats: EvalStats
    public let latencyP50: EvalLatency?

    private enum CodingKeys: String, CodingKey {
        case dimension
        case taskID = "task_id"
        case think
        case stats
        case latencyP50 = "latency_p50"
    }
}

/// One dimension's task results (the Python `DimensionReport`).
public struct EvalDimension: Sendable, Decodable, Equatable {
    public let dimension: String
    public let tasks: [EvalTaskResult]
}

/// How a report's model compares with the recommended one (the Python `ModelVerdict`).
///
/// The server writes `summary`; the app shows it as sent and reads `code` only to
/// pick a tint.
public struct EvalModelVerdict: Sendable, Decodable, Equatable {
    /// The verdict code: `recommended`, `comparable`, `above`, `weaker`,
    /// `not_fit_safety`, or `not_fit_latency`.
    public let code: String
    /// The sentence to show for the verdict.
    public let summary: String
}

/// The full eval report (the Python `EvalReport`, via `dataclasses.asdict`).
public struct EvalReport: Sendable, Decodable, Equatable {
    /// The eval suite's own version, for compatibility across a report's lifetime.
    public let suiteVersion: String
    /// The backend tag under test.
    public let modelTag: String
    /// Every think mode this run scored.
    public let thinkModes: [String]
    /// Where the run executed, for labeling a report against its host.
    public let hostLabel: String
    /// When the report was generated, ISO-8601.
    public let generatedAt: String
    /// The scored dimensions.
    public let dimensions: [EvalDimension]
    /// Whether every latency figure in this report came from a real, timed run
    /// (false for a report stitched from cached or partial draws).
    public let latencyAuthoritative: Bool
    /// How the model compares with the recommended one, or nil when the server could
    /// not work a verdict out.
    public let verdict: EvalModelVerdict?
    /// Free-form notes the suite attached to the run.
    public let notes: [String]

    private enum CodingKeys: String, CodingKey {
        case suiteVersion = "suite_version"
        case modelTag = "model_tag"
        case thinkModes = "think_modes"
        case hostLabel = "host_label"
        case generatedAt = "generated_at"
        case dimensions
        case latencyAuthoritative = "latency_authoritative"
        case verdict
        case notes
    }
}
