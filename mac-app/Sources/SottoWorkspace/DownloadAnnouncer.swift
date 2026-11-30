// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import Foundation

/// Decides what a screen reader should be told about a download, and when.
///
/// A pull runs for minutes and changes only a bar and a label, so a VoiceOver user would
/// hear nothing after pressing Download. This says the milestones (a quarter at a time,
/// and never more often than `minimumGap`) and the outcome (once). Pure, so the view only
/// posts what it returns.
struct DownloadAnnouncer {
    /// The least time between two progress announcements.
    static let minimumGap: TimeInterval = 10

    private var announcedOutcome = false
    private var lastQuarter = 0
    private var lastProgressAt: Date?
    /// The biggest layer seen. Only it counts as overall progress: a pull is a few large
    /// layers and several tiny ones, and a tiny one would repeat every quarter.
    private var largestTotal: Int64 = 0

    /// What to say when the operator stops a download.
    static func stopped(_ tag: String) -> String {
        "The download of \(tag) was stopped."
    }

    /// What to say now, or nil for nothing.
    ///
    /// - Parameters:
    ///   - download: The download as it stands, or nil when there is none.
    ///   - errorMessage: The failure in words, when there is one.
    ///   - now: The time of this change.
    mutating func next(for download: ModelDownload?, errorMessage: String?, now: Date) -> String? {
        guard let download else {
            self = DownloadAnnouncer()
            return nil
        }
        switch download.state {
        case .running:
            announcedOutcome = false
            return progress(download, now: now)
        case .finished:
            return outcome("\(download.tag) finished downloading.")
        case .failed:
            let reason = errorMessage.map { " \($0)" } ?? ""
            return outcome("The download of \(download.tag) failed.\(reason)")
        case .cancelled:
            return outcome(Self.stopped(download.tag))
        }
    }

    private mutating func outcome(_ words: String) -> String? {
        guard !announcedOutcome else {
            return nil
        }
        announcedOutcome = true
        lastQuarter = 0
        lastProgressAt = nil
        largestTotal = 0
        return words
    }

    private mutating func progress(_ download: ModelDownload, now: Date) -> String? {
        guard let fraction = download.fraction, let total = download.total else {
            return nil
        }
        if total < largestTotal {
            return nil
        }
        if total > largestTotal {
            largestTotal = total
            lastQuarter = 0
        }
        let quarter = min(3, Int(fraction * 4))
        // A new layer starts the count again; that is not progress to announce.
        if quarter < lastQuarter {
            lastQuarter = quarter
            return nil
        }
        guard quarter > lastQuarter else {
            return nil
        }
        if let lastProgressAt, now.timeIntervalSince(lastProgressAt) < Self.minimumGap {
            return nil
        }
        lastQuarter = quarter
        lastProgressAt = now
        return "\(download.tag), \(quarter * 25) percent downloaded."
    }
}
