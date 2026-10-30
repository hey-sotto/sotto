// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import Foundation

/// Receives the model the orchestrator reports it served a reply with.
///
/// The Chats surface reports through this seam, so a test can record the reports
/// without the shared `ServedModels` feed.
@MainActor
public protocol ServedModelSink: AnyObject {
    /// Reports that the orchestrator answered a turn with `model`.
    ///
    /// - Parameter model: The served backend tag, as the reply's `model` field named it.
    func report(_ model: String)
}

/// The app-wide feed of served-model reports, the Mac twin of the phone's
/// `ServedModels`.
///
/// Each reply names the model that answered it, and the Models surface applies that as
/// the model in use, so the Mac shows the model that actually answered even when the
/// phone switched it a moment ago. Reports are not deduplicated: a repeat of the same
/// tag still corrects a surface that moved since the last report.
@MainActor
public final class ServedModels: ServedModelSink {
    private var observers: [(String) -> Void] = []

    /// Creates an empty feed.
    public init() {}

    /// Calls `handler` with every later report, on the main actor, in order.
    ///
    /// - Parameter handler: Receives each reported tag. Capture the observer weakly:
    ///   the feed keeps the handler for its own lifetime.
    public func observe(_ handler: @escaping (String) -> Void) {
        observers.append(handler)
    }

    public func report(_ model: String) {
        for observer in observers {
            observer(model)
        }
    }
}
