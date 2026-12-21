// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

import Foundation
@testable import SottoWorkspace
import Supervisor
import XCTest

@MainActor
final class MacTranscriptionModelTests: XCTestCase {
    private func waitUntil(_ condition: () -> Bool) async {
        for _ in 0 ..< 500 where !condition() {
            try? await Task.sleep(nanoseconds: 10_000_000)
        }
    }

    // swiftlint:disable:next large_tuple
    typealias Rig = (MacTranscriptionModel, FakePreferences, FakeInstaller, FakeSupervising)

    private func make(
        enabled: Bool = false,
        acknowledged: Bool = false,
        installed: Bool = false,
        failure: RecognizerInstallError? = nil,
        blocking: Bool = false,
        gated: Bool = false
    ) -> Rig {
        let preferences = FakePreferences(isEnabled: enabled, noticeAcknowledged: acknowledged)
        let installer = FakeInstaller(installed: installed, failure: failure, blocking: blocking, gated: gated)
        let supervising = FakeSupervising()
        let model = MacTranscriptionModel(preferences: preferences, installer: installer, supervisor: supervising)
        installer.model = model
        return (model, preferences, installer, supervising)
    }

    func testStartsOffAndTouchesNothing() {
        let (model, _, installer, supervising) = make()
        XCTAssertEqual(model.phase, .off)
        XCTAssertEqual(installer.installCalls, 0)
        XCTAssertEqual(supervising.events, [])
    }

    func testFirstEnableShowsTheNoticeBeforeDownloadingAnything() async {
        let (model, preferences, installer, _) = make()
        await model.requestEnable()
        XCTAssertEqual(model.phase, .confirming)
        XCTAssertEqual(installer.installCalls, 0)
        XCTAssertFalse(preferences.isEnabled)
        XCTAssertTrue(model.notice.contains("this Mac"))
        XCTAssertTrue(model.notice.contains("memory"))
    }

    func testConfirmingInstallsStartsTheServiceAndRemembersTheChoice() async {
        let (model, preferences, installer, supervising) = make()
        await model.requestEnable()
        await model.confirmEnable()
        XCTAssertEqual(model.phase, .active)
        XCTAssertEqual(installer.installCalls, 1)
        XCTAssertEqual(supervising.events, ["start"])
        XCTAssertTrue(preferences.isEnabled)
        XCTAssertTrue(preferences.noticeAcknowledged)
    }

    func testProgressIsShownWhileInstalling() async {
        let (model, _, installer, _) = make()
        await model.requestEnable()
        await model.confirmEnable()
        XCTAssertEqual(installer.phasesSeen, [.installing(.downloading(0.5)), .installing(.verifying)])
    }

    func testAcknowledgedNoticeAndInstalledModelEnableAtOnce() async {
        let (model, preferences, installer, supervising) = make(acknowledged: true, installed: true)
        await model.requestEnable()
        XCTAssertEqual(model.phase, .active)
        XCTAssertEqual(installer.installCalls, 0)
        XCTAssertEqual(supervising.events, ["start"])
        XCTAssertTrue(preferences.isEnabled)
    }

    func testAFailedInstallLeavesTheServiceOffWithAPlainMessage() async {
        let (model, preferences, _, supervising) = make(failure: .checksumMismatch)
        await model.requestEnable()
        await model.confirmEnable()
        guard case let .failed(message) = model.phase else { return XCTFail("expected failed, got \(model.phase)") }
        XCTAssertTrue(message.contains("did not match"))
        XCTAssertFalse(preferences.isEnabled)
        XCTAssertEqual(supervising.events, [])
    }

    func testOfflineSaysSoAndOffersARetry() async {
        let (model, _, _, _) = make(acknowledged: true, failure: .offline)
        await model.requestEnable()
        guard case let .failed(message) = model.phase else { return XCTFail("expected failed") }
        XCTAssertTrue(message.lowercased().contains("connect"))
        await model.retry()
        guard case .failed = model.phase else { return XCTFail("expected failed again") }
    }

    func testDisableStopsTheServiceAndKeepsTheModel() async {
        let (model, preferences, installer, supervising) = make(enabled: true, acknowledged: true, installed: true)
        await model.resume()
        XCTAssertEqual(model.phase, .active)
        await model.disable()
        XCTAssertEqual(model.phase, .off)
        XCTAssertFalse(preferences.isEnabled)
        XCTAssertEqual(supervising.events, ["start", "stop"])
        XCTAssertEqual(installer.removeCalls, 0)
    }

    func testDisablingDuringAnInstallCancelsIt() async {
        let (model, preferences, installer, supervising) = make(acknowledged: true, blocking: true)
        let enabling = Task { await model.requestEnable() }
        await waitUntil { installer.started }
        await model.disable()
        await enabling.value
        XCTAssertTrue(installer.cancelled)
        XCTAssertEqual(model.phase, .off)
        XCTAssertFalse(preferences.isEnabled)
        XCTAssertEqual(supervising.events, ["stop"])
    }

    func testCancelInstallStopsTheDownloadAndLeavesTheSwitchOff() async {
        let (model, preferences, installer, supervising) = make(acknowledged: true, blocking: true)
        let enabling = Task { await model.requestEnable() }
        await waitUntil { installer.started }
        model.cancelInstall()
        await enabling.value
        XCTAssertTrue(installer.cancelled)
        XCTAssertEqual(model.phase, .off)
        XCTAssertFalse(preferences.isEnabled)
        XCTAssertEqual(supervising.events, [])
    }

    func testCancelShowsStoppingUntilTheInstallActuallyReturns() async {
        let (model, _, installer, _) = make(acknowledged: true, gated: true)
        let enabling = Task { await model.requestEnable() }
        await waitUntil { installer.started }
        model.cancelInstall()
        XCTAssertEqual(model.phase, .stopping)
        XCTAssertFalse(model.isOn)
        installer.release()
        await enabling.value
        XCTAssertEqual(model.phase, .off)
    }

    func testEnablingAgainWhileACancelledInstallUnwindsStartsNoSecondInstall() async {
        let (model, _, installer, supervising) = make(acknowledged: true, gated: true)
        let first = Task { await model.requestEnable() }
        await waitUntil { installer.started }
        let disabling = Task { await model.disable() }
        await waitUntil { model.phase == .stopping }
        XCTAssertEqual(model.phase, .stopping)

        await model.requestEnable()
        XCTAssertEqual(installer.installCalls, 1, "the first install still holds the partial file")
        XCTAssertEqual(model.phase, .stopping)

        installer.release()
        await first.value
        await disabling.value
        XCTAssertEqual(model.phase, .off)
        XCTAssertEqual(supervising.events, ["stop"])

        await model.requestEnable()
        XCTAssertEqual(installer.installCalls, 2)
        XCTAssertEqual(model.phase, .active)
    }

    func testEnablingDuringTheStopStartsNoInstall() async {
        let (model, _, installer, supervising) = make(acknowledged: true, blocking: true)
        supervising.gateStop = true
        let disabling = Task { await model.disable() }
        await waitUntil { supervising.stopStarted }
        await model.requestEnable()
        XCTAssertEqual(installer.installCalls, 0, "an enable during the stop is refused")
        supervising.releaseStop()
        await disabling.value
        XCTAssertEqual(model.phase, .off)
        XCTAssertEqual(installer.installCalls, 0)
    }

    func testEnablingDuringTheStopOfAnInstalledModelIsRefused() async {
        let (model, preferences, _, supervising) = make(enabled: true, acknowledged: true, installed: true)
        await model.resume()
        supervising.gateStop = true
        let disabling = Task { await model.disable() }
        await waitUntil { supervising.stopStarted }
        XCTAssertEqual(model.phase, .stopping)
        await model.requestEnable()
        XCTAssertEqual(model.phase, .stopping, "an enable during the stop is refused")
        supervising.releaseStop()
        await disabling.value
        XCTAssertEqual(model.phase, .off)
        XCTAssertFalse(preferences.isEnabled)
        XCTAssertEqual(supervising.events, ["start", "stop"], "the recognizer was not started again")
    }

    func testRemovingAnInstalledModelDeletesItOnlyAfterTheStopReturns() async {
        let (model, _, installer, supervising) = make(enabled: true, acknowledged: true, installed: true)
        await model.resume()
        supervising.gateStop = true
        let removing = Task { await model.removeModel() }
        await waitUntil { supervising.stopStarted }
        await model.requestEnable()
        XCTAssertEqual(installer.removeCalls, 0, "the recognizer is still running")
        supervising.releaseStop()
        await removing.value
        XCTAssertEqual(installer.removeCalls, 1)
        XCTAssertEqual(model.phase, .off)
        XCTAssertEqual(supervising.events, ["start", "stop"])
    }

    func testNewFailuresReadInPlainWords() async {
        let (space, _, _, _) = make(acknowledged: true, failure: .insufficientSpace)
        await space.requestEnable()
        guard case let .failed(spaceMessage) = space.phase else { return XCTFail("expected failed") }
        XCTAssertTrue(spaceMessage.contains("space"))
        let (big, _, _, _) = make(acknowledged: true, failure: .oversizedDownload)
        await big.requestEnable()
        guard case let .failed(bigMessage) = big.phase else { return XCTFail("expected failed") }
        XCTAssertTrue(bigMessage.contains("larger"))
    }

    func testResumeAtLaunchStartsOnlyWhenEnabledAndInstalled() async {
        let (enabled, _, _, supervisingA) = make(enabled: true, acknowledged: true, installed: true)
        await enabled.resume()
        XCTAssertEqual(supervisingA.events, ["start"])

        let (off, _, _, supervisingB) = make()
        await off.resume()
        XCTAssertEqual(supervisingB.events, [])
        XCTAssertEqual(off.phase, .off)

        // Enabled but the model was deleted: never download without being asked.
        let (missing, preferences, installer, supervisingC) = make(enabled: true, acknowledged: true)
        await missing.resume()
        XCTAssertEqual(supervisingC.events, [])
        XCTAssertEqual(installer.installCalls, 0)
        XCTAssertFalse(preferences.isEnabled)
        XCTAssertEqual(missing.phase, .off)
    }

    func testCancellingTheNoticeChangesNothing() async {
        let (model, preferences, _, _) = make()
        await model.requestEnable()
        model.cancelEnable()
        XCTAssertEqual(model.phase, .off)
        XCTAssertFalse(preferences.noticeAcknowledged)
    }

    func testRemovingTheModelDisablesAndDeletesIt() async {
        let (model, _, installer, supervising) = make(enabled: true, acknowledged: true, installed: true)
        await model.resume()
        await model.removeModel()
        XCTAssertEqual(installer.removeCalls, 1)
        XCTAssertEqual(supervising.events, ["start", "stop"])
        XCTAssertEqual(model.phase, .off)
    }
}

final class FakePreferences: MacTranscriptionPreferences, @unchecked Sendable {
    var isEnabled: Bool
    var noticeAcknowledged: Bool

    init(isEnabled: Bool, noticeAcknowledged: Bool) {
        self.isEnabled = isEnabled
        self.noticeAcknowledged = noticeAcknowledged
    }
}

final class FakeInstaller: RecognizerInstalling, @unchecked Sendable {
    var installed: Bool
    let failure: RecognizerInstallError?
    private(set) var installCalls = 0
    private(set) var removeCalls = 0
    private(set) var phasesSeen: [MacTranscriptionModel.Phase] = []
    @MainActor weak var model: MacTranscriptionModel?
    /// Waits for cancellation instead of finishing.
    let blocking: Bool
    /// Keeps running through a cancel until `release()`, then throws, like a blocking extraction.
    let gated: Bool
    private(set) var started = false
    private(set) var cancelled = false
    private var released = false

    init(installed: Bool, failure: RecognizerInstallError?, blocking: Bool = false, gated: Bool = false) {
        self.installed = installed
        self.failure = failure
        self.blocking = blocking
        self.gated = gated
    }

    func release() {
        released = true
    }

    var isInstalled: Bool {
        installed
    }

    func install(progress: @Sendable (RecognizerInstallProgress) -> Void) async throws {
        installCalls += 1
        started = true
        if gated, installCalls == 1 {
            while !released {
                try? await Task.sleep(nanoseconds: 5_000_000)
            }
            try Task.checkCancellation()
        }
        if blocking {
            do {
                try await Task.sleep(nanoseconds: 3_000_000_000)
            } catch {
                cancelled = true
                throw error
            }
        }
        progress(.downloading(0.5))
        await settle()
        progress(.verifying)
        await settle()
        if let failure {
            throw failure
        }
        installed = true
    }

    func remove() {
        removeCalls += 1
        installed = false
    }

    private func settle() async {
        for _ in 0 ..< 5 {
            await Task.yield()
        }
        let phase = await MainActor.run { self.model?.phase }
        if let phase, case .installing = phase {
            phasesSeen.append(phase)
        }
    }
}

final class FakeSupervising: RecognizerSupervising, @unchecked Sendable {
    private(set) var events: [String] = []
    /// Holds `stopRecognizer()` until `releaseStop()`.
    var gateStop = false
    private(set) var stopStarted = false
    private var stopReleased = false

    func releaseStop() {
        stopReleased = true
    }

    func startRecognizer() async {
        events.append("start")
    }

    func stopRecognizer() async {
        events.append("stop")
        stopStarted = true
        while gateStop, !stopReleased {
            try? await Task.sleep(nanoseconds: 5_000_000)
        }
    }
}
