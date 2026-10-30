// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import OrchestratorClient

/// What the Models surface is doing right now.
///
/// A download is deliberately not a phase: it runs for minutes, and the rest of the
/// surface (reading the catalog, switching the active model) stays usable while it
/// does. Its state lives in `ModelDownload` instead, on its own row.
public enum ModelsPhase: Sendable, Equatable {
    /// Nothing in flight.
    case idle
    /// Reading the catalog.
    case loading
    /// A switch to another model is in flight.
    case switching
}

/// One model the Models pane lists, with what the pane says about it.
///
/// A row can stand for a model that is not on this Mac: the recommended one is always
/// listed, so a fresh mini shows what to download.
public struct ModelRow: Identifiable, Equatable, Sendable {
    /// The backend tag.
    public let tag: String
    /// The installed model, or nil when the recommended model is not on this Mac.
    public let installed: InstalledModel?
    /// Whether this is the recommended model.
    public let isRecommended: Bool
    /// Whether every turn runs on this model.
    public let isInUse: Bool
    /// How the model compares with the recommended one, or nil when not evaluated.
    public let evaluation: ModelEvaluation?

    public var id: String {
        tag
    }

    /// The verdict line the row shows: the server's own sentence when there is one.
    public var verdictLine: String {
        guard installed != nil else {
            return "Not installed"
        }
        return evaluation?.summary ?? "Not evaluated"
    }
}

/// One model download in progress, or the one that just ended.
///
/// The tag is fixed for the life of the download; everything else is the last line the
/// backend sent, plus how it ended.
public struct ModelDownload: Sendable, Equatable {
    /// How a download is going.
    public enum State: Sendable, Equatable {
        /// Bytes are still moving.
        case running
        /// The backend reported the terminal success line.
        case finished
        /// The download failed, or stopped before it reported success.
        case failed
        /// The human stopped it.
        case cancelled
    }

    /// The backend tag being downloaded.
    public let tag: String
    /// The backend's last status word, for example `pulling manifest`.
    public private(set) var status: String
    /// Bytes transferred in the current layer, or nil when nothing measurable moved.
    public private(set) var completed: Int64?
    /// Total bytes of the current layer, or nil.
    public private(set) var total: Int64?
    /// How the download is going.
    public internal(set) var state: State

    /// Creates a download that has just started.
    public init(tag: String, status: String = "starting", state: State = .running) {
        self.tag = tag
        self.status = status
        self.state = state
    }

    /// Whether bytes are still moving, which is what gates a second download.
    public var isRunning: Bool {
        state == .running
    }

    /// How far along the current transfer is, or nil when nothing measurable is moving.
    public var fraction: Double? {
        guard let total, total > 0, let completed else {
            return nil
        }
        return min(1, Double(completed) / Double(total))
    }

    /// Folds one progress line in.
    ///
    /// The byte counts are replaced rather than merged: they describe the layer the
    /// backend is on, and the manifest, verify, and write phases carry none. Keeping
    /// the previous layer's numbers would freeze the bar at a stale percentage.
    mutating func apply(_ progress: ModelPullProgress) {
        status = progress.status
        completed = progress.completed
        total = progress.total
    }
}

/// One eval run in progress, or the one that just ended.
///
/// Mirrors `ModelDownload`: the tag is fixed for the life of the run, and everything
/// else is the last progress line plus how it ended. Unlike a download, a finished run
/// carries its result (the `EvalReport`) rather than a bare "done", since that report
/// is the whole point of running it.
public struct ModelEval: Sendable, Equatable {
    /// How an eval run is going.
    public enum State: Sendable, Equatable {
        /// Draws are still being scored.
        case running
        /// The run finished and produced its report.
        case finished(EvalReport)
        /// The run failed, or stopped before it reported a result.
        case failed(String)
        /// The human stopped it.
        case cancelled
    }

    /// The backend tag being evaluated.
    public let tag: String
    /// The cell this run is currently scoring, or nil before the first progress line.
    public private(set) var cell: EvalCell?
    /// Draws completed so far, across every cell.
    public private(set) var done: Int
    /// Draws the whole run will complete across every cell.
    public private(set) var total: Int
    /// How the run is going.
    public internal(set) var state: State

    /// Creates a run that has just started.
    public init(tag: String, state: State = .running) {
        self.tag = tag
        cell = nil
        done = 0
        total = 0
        self.state = state
    }

    /// Whether draws are still being scored, which is what gates a second run.
    public var isRunning: Bool {
        state == .running
    }

    /// How far along the run is, from `done / total`. Zero before any progress lands,
    /// and never negative or above one even if a stray line under-reports `total`.
    public var fraction: Double {
        guard total > 0 else {
            return 0
        }
        return min(1, max(0, Double(done) / Double(total)))
    }

    /// A short label for the row: which task is being scored right now.
    public var label: String {
        guard let cell else {
            return "Starting..."
        }
        return "\(cell.dimension) / \(cell.taskID)"
    }

    /// Folds one progress line in.
    mutating func apply(_ progress: EvalProgress) {
        cell = progress.cell
        done = progress.done
        total = progress.total
    }
}
