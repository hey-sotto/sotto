// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import Foundation
@testable import SottoWorkspace
import Updater
import XCTest

/// A scripted `UpdateService`: no network, no disk image, no signing key.
private final class FakeUpdateService: UpdateService, @unchecked Sendable {
    var candidate: Result<AppcastItem?, Error> = .success(nil)
    var downloaded: Result<URL, Error> = .success(URL(fileURLWithPath: "/tmp/Sotto-1.0.0.dmg"))
    var installResult: Result<Void, Error> = .success(())
    private(set) var checks: [AppVersion?] = []
    private(set) var downloads: [AppcastItem] = []
    private(set) var installs: [URL] = []

    func check(skipping: AppVersion?) async throws -> AppcastItem? {
        checks.append(skipping)
        return try candidate.get()
    }

    func download(_ item: AppcastItem, progress: @escaping @Sendable (Double) -> Void) async throws -> URL {
        downloads.append(item)
        progress(0.5)
        return try downloaded.get()
    }

    func install(_ diskImage: URL) async throws {
        installs.append(diskImage)
        try installResult.get()
    }
}

private func makeRelease(_ version: String) -> AppcastItem {
    AppcastItem(
        version: AppVersion(version)!,
        title: "Version \(version)",
        enclosureURL: URL(string: "https://updates.example.invalid/Sotto-\(version).dmg")!,
        length: 10,
        signature: "c2ln",
        minimumSystemVersion: AppVersion("14.0"),
        releaseNotesURL: nil,
        summary: "Fixes."
    )
}

/// A mutable clock the loop test advances by hand.
@MainActor
private final class ClockBox {
    var now: Date

    init(now: Date) {
        self.now = now
    }
}

@MainActor
final class UpdatesModelTests: XCTestCase {
    private var service: FakeUpdateService!
    private var preferences: InMemoryUpdaterPreferences!
    private var quits = 0

    override func setUp() {
        super.setUp()
        service = FakeUpdateService()
        preferences = InMemoryUpdaterPreferences()
        quits = 0
    }

    private func makeModel(configured: Bool = true, clock: ClockBox? = nil) -> UpdatesModel {
        UpdatesModel(
            service: configured ? service : nil,
            preferences: preferences,
            currentVersion: "0.14.0",
            now: { clock?.now ?? Date() },
            quit: { [weak self] in self?.quits += 1 }
        )
    }

    func testAnUnconfiguredBuildHasNoUpdater() async {
        let model = makeModel(configured: false)
        XCTAssertFalse(model.isConfigured)

        await model.check()

        XCTAssertEqual(model.phase, .idle)
        XCTAssertTrue(service.checks.isEmpty, "an unconfigured build contacts nothing")
    }

    func testACheckThatFindsNothingSaysSo() async {
        let model = makeModel()
        service.candidate = .success(nil)

        await model.check()

        XCTAssertEqual(model.phase, .upToDate)
        XCTAssertNotNil(model.lastCheck)
        XCTAssertNotNil(preferences.lastCheck)
    }

    func testACheckThatFindsAReleaseOffersIt() async {
        let model = makeModel()
        service.candidate = .success(makeRelease("0.15.0"))

        await model.check()

        XCTAssertEqual(model.phase, .available(makeRelease("0.15.0")))
        XCTAssertEqual(model.availableUpdate?.version, AppVersion("0.15.0"))
    }

    func testACheckPassesTheSkippedVersionThrough() async {
        preferences.skippedVersion = AppVersion("0.15.0")
        let model = makeModel()

        await model.check()

        XCTAssertEqual(service.checks, [AppVersion("0.15.0")])
    }

    func testAFailedCheckShowsWhyAndDoesNotCountAsACheck() async {
        let model = makeModel()
        service.candidate = .failure(URLError(.timedOut))

        await model.check()

        guard case let .failed(message) = model.phase else {
            return XCTFail("expected a failure, got \(model.phase)")
        }
        XCTAssertFalse(message.isEmpty)
        // The 24-hour timer must not be reset by a check that never reached the feed.
        XCTAssertNil(preferences.lastCheck)
    }

    func testDownloadingReportsProgressAndEndsReadyToInstall() async {
        let model = makeModel()
        service.candidate = .success(makeRelease("0.15.0"))
        await model.check()

        await model.download()

        XCTAssertEqual(service.downloads.map(\.version), [AppVersion("0.15.0")])
        XCTAssertEqual(model.phase, .readyToInstall(makeRelease("0.15.0")))
        XCTAssertEqual(model.downloadProgress, 1)
    }

    func testDownloadingNothingIsANoOp() async {
        let model = makeModel()
        await model.download()
        XCTAssertTrue(service.downloads.isEmpty)
        XCTAssertEqual(model.phase, .idle)
    }

    func testAFailedDownloadSurfacesAndKeepsTheOffer() async {
        let model = makeModel()
        service.candidate = .success(makeRelease("0.15.0"))
        service.downloaded = .failure(UpdateError.signatureMismatch)
        await model.check()

        await model.download()

        guard case let .failed(message) = model.phase else {
            return XCTFail("expected a failure, got \(model.phase)")
        }
        XCTAssertTrue(message.lowercased().contains("signature"), message)
        XCTAssertNotNil(model.availableUpdate, "the release is still there to retry")
    }

    func testInstallingSwapsAndQuits() async {
        let model = makeModel()
        service.candidate = .success(makeRelease("0.15.0"))
        await model.check()
        await model.download()

        await model.install()

        XCTAssertEqual(service.installs, [URL(fileURLWithPath: "/tmp/Sotto-1.0.0.dmg")])
        // The swap helper is waiting on this process; quitting is what lets it run.
        XCTAssertEqual(quits, 1)
    }

    func testInstallingBeforeADownloadDoesNothing() async {
        let model = makeModel()
        service.candidate = .success(makeRelease("0.15.0"))
        await model.check()

        await model.install()

        XCTAssertTrue(service.installs.isEmpty)
        XCTAssertEqual(quits, 0)
    }

    func testAFailedInstallDoesNotQuit() async {
        let model = makeModel()
        service.candidate = .success(makeRelease("0.15.0"))
        service.installResult = .failure(InstallError.identityMismatch)
        await model.check()
        await model.download()

        await model.install()

        XCTAssertEqual(quits, 0)
        guard case .failed = model.phase else {
            return XCTFail("expected a failure, got \(model.phase)")
        }
    }

    func testSkippingRemembersTheVersionAndClearsTheOffer() async {
        let model = makeModel()
        service.candidate = .success(makeRelease("0.15.0"))
        await model.check()

        model.skip()

        XCTAssertEqual(preferences.skippedVersion, AppVersion("0.15.0"))
        XCTAssertEqual(model.phase, .upToDate)
        XCTAssertNil(model.availableUpdate)
    }

    func testTheAutomaticSwitchIsWrittenThrough() {
        let model = makeModel()
        XCTAssertTrue(model.checksAutomatically)

        model.setChecksAutomatically(false)

        XCTAssertFalse(preferences.checksAutomatically)
        XCTAssertFalse(model.checksAutomatically)
    }

    func testTheLaunchCheckHonorsTheSwitch() async {
        preferences.checksAutomatically = false
        let model = makeModel(clock: ClockBox(now: Date(timeIntervalSince1970: 2_000_000)))

        await model.checkOnLaunch()

        XCTAssertTrue(service.checks.isEmpty, "the user turned automatic checks off")
    }

    func testTheLaunchCheckRunsAtMostOncePerDay() async {
        let day = Date(timeIntervalSince1970: 2_000_000)
        preferences.lastCheck = day
        let clock = ClockBox(now: day.addingTimeInterval(3600))
        let model = makeModel(clock: clock)

        await model.checkOnLaunch()
        XCTAssertTrue(service.checks.isEmpty, "checked an hour ago")

        clock.now = day.addingTimeInterval(25 * 3600)
        await model.checkOnLaunch()
        XCTAssertEqual(service.checks.count, 1)
    }

    func testTheAutomaticLoopKeepsCheckingWhileTheAppRuns() async {
        // The window can be closed for days on an appliance, so the daily check cannot
        // hang off a window's lifetime; the loop is what makes "once a day" true.
        let clock = ClockBox(now: Date(timeIntervalSince1970: 2_000_000))
        let model = makeModel(clock: clock)
        var sleeps: [TimeInterval] = []

        await model.runAutomaticChecks(
            interval: 3600,
            iterations: 3,
            sleep: { seconds in
                sleeps.append(seconds)
                clock.now = clock.now.addingTimeInterval(seconds)
            }
        )

        XCTAssertEqual(sleeps, [3600, 3600, 3600])
        // Three wake-ups an hour apart, but only the first is a full day past the last
        // check, so exactly one check reaches the feed.
        XCTAssertEqual(service.checks.count, 1)

        // A day later the next wake-up checks again.
        clock.now = clock.now.addingTimeInterval(25 * 3600)
        await model.runAutomaticChecks(interval: 3600, iterations: 1, sleep: { _ in })
        XCTAssertEqual(service.checks.count, 2)
    }

    func testTheAutomaticLoopDoesNothingForAnUnconfiguredBuild() async {
        let model = makeModel(configured: false)
        var slept = false
        await model.runAutomaticChecks(interval: 60, iterations: 5, sleep: { _ in slept = true })
        XCTAssertFalse(slept, "a build with no feed starts no timer at all")
    }

    func testTheLaunchCheckRunsOnAFreshInstall() async {
        let model = makeModel(clock: ClockBox(now: Date(timeIntervalSince1970: 2_000_000)))
        await model.checkOnLaunch()
        XCTAssertEqual(service.checks.count, 1)
    }
}
