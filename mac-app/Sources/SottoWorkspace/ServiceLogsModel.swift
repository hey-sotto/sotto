// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import Combine
import Foundation
import Supervisor

/// The view model behind the Services log viewer: which service is shown, its captured
/// lines, and the follow loop that keeps them current.
///
/// It reads through `ServiceLogReading`, so the whole surface is driven by a scripted
/// double in the unit gate and never needs a real child process.
///
/// **Following is a poll, not a subscription.** The store is written from the pipe read
/// queues of every supervised child, and pushing each line up to the main actor as it
/// lands would put a per-line hop on the path of a service that can be very chatty at
/// startup. A twice-a-second read of a bounded in-memory buffer costs nothing and stays
/// smooth no matter how loud the child is.
@MainActor
public final class ServiceLogsModel: ObservableObject {
    /// The shown service's captured lines, oldest first.
    @Published public private(set) var lines: [ServiceLogLine] = []
    /// The raw id of the shown service, or nil when none is shown.
    @Published public private(set) var serviceID: String?

    private let source: ServiceLogReading
    private let pollInterval: Duration
    private var follower: Task<Void, Never>?
    private var shown: ManagedService?

    /// Creates the model over its log source.
    ///
    /// - Parameters:
    ///   - source: The store to read captured output from.
    ///   - pollInterval: How often the follow loop re-reads. Defaults to 500 ms.
    public init(source: ServiceLogReading, pollInterval: Duration = .milliseconds(500)) {
        self.source = source
        self.pollInterval = pollInterval
    }

    deinit {
        follower?.cancel()
    }

    /// Shows one service's log, or nothing when `serviceID` is nil.
    ///
    /// An id that names no managed service is treated as nothing shown rather than as an
    /// error: the caller is the services list, so a stale id means the fleet changed, not
    /// that anything went wrong.
    ///
    /// - Parameter serviceID: The raw `ManagedService` id to show, or nil.
    public func show(serviceID: String?) {
        let resolved = serviceID.flatMap(ManagedService.init(rawValue:))
        self.serviceID = resolved?.rawValue
        shown = resolved
        refresh()
    }

    /// Re-reads the shown service's lines.
    public func refresh() {
        guard let shown else {
            lines = []
            return
        }
        let latest = source.lines(for: shown)
        // Assigning an identical array would still publish, and a list redrawing twice a
        // second while a service sits quiet is a visible scroll jitter for no reason.
        guard latest != lines else {
            return
        }
        lines = latest
    }

    /// Drops the shown service's captured lines from the buffer and the viewer.
    ///
    /// The persisted file is deliberately untouched: this is a "clear the screen"
    /// control, not a delete, and an operator who clears the noise before reproducing a
    /// bug should still be able to hand over the whole file afterwards.
    public func clear() {
        guard let shown else {
            return
        }
        source.clear(shown)
        lines = []
    }

    /// The shown service's log as plain text, ready to save.
    public func exportText() -> String {
        guard let shown else {
            return ""
        }
        return source.exportText(for: shown)
    }

    /// The filename to offer when saving the shown service's log.
    public var exportFilename: String {
        guard let shown else {
            return "sotto.log"
        }
        return "sotto-\(shown.rawValue).log"
    }

    /// Starts the follow loop if it is not already running.
    public func startFollowing() {
        guard follower == nil else {
            return
        }
        follower = Task { [weak self, pollInterval] in
            while !Task.isCancelled {
                guard let self else {
                    return
                }
                refresh()
                try? await Task.sleep(for: pollInterval)
            }
        }
    }

    /// Cancels the follow loop.
    public func stopFollowing() {
        follower?.cancel()
        follower = nil
    }
}
