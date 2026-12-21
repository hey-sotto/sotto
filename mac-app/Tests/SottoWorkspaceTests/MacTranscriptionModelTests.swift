// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

import Foundation
@testable import SottoWorkspace
import Supervisor
import XCTest

@MainActor
final class MacTranscriptionModelTests: XCTestCase {
    // swiftlint:disable:next large_tuple
    typealias Rig = (MacTranscriptionModel, FakePreferences, FakeInstaller, FakeSupervising)

    private func make(
        enabled: Bool = false,
        acknowledged: Bool = false,
        installed: Bool = false,
        failure: RecognizerInstallError? = nil
    ) -> Rig {
        let preferences = FakePreferences(isEnabled: enabled, noticeAcknowledged: acknowledged)
        let installer = FakeInstaller(installed: installed, failure: failure)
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

    init(installed: Bool, failure: RecognizerInstallError?) {
        self.installed = installed
        self.failure = failure
    }

    var isInstalled: Bool {
        installed
    }

    func install(progress: @Sendable (RecognizerInstallProgress) -> Void) async throws {
        installCalls += 1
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

    func startRecognizer() async {
        events.append("start")
    }

    func stopRecognizer() async {
        events.append("stop")
    }
}
