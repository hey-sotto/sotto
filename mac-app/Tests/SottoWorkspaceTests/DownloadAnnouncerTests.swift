// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import Foundation
import OrchestratorClient
@testable import SottoWorkspace
import Testing

@Suite("Download announcements")
struct DownloadAnnouncerTests {
    private let start = Date(timeIntervalSince1970: 1000)

    private func running(_ completed: Int64, of total: Int64 = 100) -> ModelDownload {
        var download = ModelDownload(tag: "fake-model:1b")
        download.apply(ModelPullProgress(status: "pulling abc", total: total, completed: completed))
        return download
    }

    @Test("a quarter is announced once, and a throttle holds the next one back")
    func milestonesThrottled() {
        var announcer = DownloadAnnouncer()
        #expect(announcer.next(for: running(10), errorMessage: nil, now: start) == nil)
        #expect(announcer.next(for: running(30), errorMessage: nil, now: start)?.contains("25 percent") == true)
        #expect(announcer.next(for: running(35), errorMessage: nil, now: start) == nil)
        // 50 percent arrives two seconds later: too soon, so it waits for the next change.
        #expect(announcer.next(for: running(55), errorMessage: nil, now: start + 2) == nil)
        #expect(announcer.next(for: running(56), errorMessage: nil, now: start + 12)?.contains("50 percent") == true)
    }

    @Test("a new layer restarting at zero is not announced as progress")
    func newLayerSilent() {
        var announcer = DownloadAnnouncer()
        _ = announcer.next(for: running(80), errorMessage: nil, now: start)
        #expect(announcer.next(for: running(5), errorMessage: nil, now: start + 30) == nil)
    }

    @Test("a smaller layer after the big one does not repeat the milestones")
    func smallLayerSilent() {
        var announcer = DownloadAnnouncer()
        let first = announcer.next(for: running(300, of: 1000), errorMessage: nil, now: start)
        #expect(first?.contains("25 percent") == true)
        let second = announcer.next(for: running(900, of: 1000), errorMessage: nil, now: start + 20)
        #expect(second?.contains("75 percent") == true)
        // A 10 byte layer runs through every quarter later on: none of it is overall progress.
        #expect(announcer.next(for: running(3, of: 10), errorMessage: nil, now: start + 40) == nil)
        #expect(announcer.next(for: running(6, of: 10), errorMessage: nil, now: start + 60) == nil)
        #expect(announcer.next(for: running(10, of: 10), errorMessage: nil, now: start + 80) == nil)
    }

    @Test("a small layer first does not stop the big one being announced")
    func bigLayerAfterSmall() {
        var announcer = DownloadAnnouncer()
        _ = announcer.next(for: running(3, of: 10), errorMessage: nil, now: start)
        let words = announcer.next(for: running(600, of: 1000), errorMessage: nil, now: start + 20)
        #expect(words?.contains("50 percent") == true)
    }

    @Test("stopping is spoken with the tag")
    func stoppedWords() {
        #expect(DownloadAnnouncer.stopped("fake-model:1b") == "The download of fake-model:1b was stopped.")
    }

    @Test("a finished download is announced once")
    func finishedOnce() {
        var announcer = DownloadAnnouncer()
        var done = running(100)
        done.state = .finished
        #expect(announcer.next(for: done, errorMessage: nil, now: start)?.contains("finished") == true)
        #expect(announcer.next(for: done, errorMessage: nil, now: start + 1) == nil)
    }

    @Test("a failure is announced once, with the reason")
    func failureWithReason() {
        var announcer = DownloadAnnouncer()
        var failed = running(10)
        failed.state = .failed
        let words = announcer.next(for: failed, errorMessage: "Disk full.", now: start)
        #expect(words?.contains("failed") == true)
        #expect(words?.contains("Disk full.") == true)
        #expect(announcer.next(for: failed, errorMessage: "Disk full.", now: start + 1) == nil)
    }

    @Test("a second download is announced afresh after the first ended")
    func secondDownload() {
        var announcer = DownloadAnnouncer()
        var failed = running(10)
        failed.state = .failed
        _ = announcer.next(for: failed, errorMessage: nil, now: start)
        _ = announcer.next(for: nil, errorMessage: nil, now: start + 1)
        _ = announcer.next(for: running(5), errorMessage: nil, now: start + 2)
        var done = running(100)
        done.state = .finished
        #expect(announcer.next(for: done, errorMessage: nil, now: start + 3) != nil)
    }
}
