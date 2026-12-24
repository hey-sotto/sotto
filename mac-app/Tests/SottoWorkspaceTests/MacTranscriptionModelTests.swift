// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

import Foundation
@testable import SottoWorkspace
import Supervisor
import XCTest

@MainActor
final class MacTranscriptionModelTests: MacTranscriptionTestCase {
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

    func testAStartThatNeverGetsReadyShowsAsFailedNotActive() async {
        let (model, preferences, _, supervising) = make(acknowledged: true, installed: true)
        supervising.startSucceeds = false
        await model.requestEnable()
        guard case let .failed(message) = model.phase else { return XCTFail("expected failed, got \(model.phase)") }
        XCTAssertTrue(message.contains("did not start"))
        XCTAssertFalse(model.isOn)
        XCTAssertTrue(preferences.isEnabled, "the owner still wants it on, so the next launch tries again")
        supervising.startSucceeds = true
        await model.retry()
        XCTAssertEqual(model.phase, .active)
    }

    func testALaunchTimeStartThatFailsShowsAsFailed() async {
        let (model, _, _, supervising) = make(enabled: true, acknowledged: true, installed: true)
        supervising.startSucceeds = false
        await model.resume()
        guard case .failed = model.phase else { return XCTFail("expected failed, got \(model.phase)") }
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
        await installer.awaitStarted()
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
        await installer.awaitStarted()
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
        await installer.awaitStarted()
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
        await installer.awaitStarted()
        let disabling = Task { await model.disable() }
        await waitForPhase(model, .stopping)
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
        await supervising.awaitStopEntered()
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
        await supervising.awaitStopEntered()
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
        await supervising.awaitStopEntered()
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
