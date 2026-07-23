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
    /// A pin (or a hand back to tier routing) is in flight.
    case switching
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
