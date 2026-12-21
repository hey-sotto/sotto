// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

import Foundation
@testable import SottoWorkspace
import Supervisor
import XCTest

/// Shared rig and controllable fakes for the `MacTranscriptionModel` tests.
@MainActor
class MacTranscriptionTestCase: XCTestCase {
    func waitUntil(_ condition: @escaping () -> Bool) async {
        for _ in 0 ..< 500 where !condition() {
            try? await Task.sleep(nanoseconds: 10_000_000)
        }
    }

    // swiftlint:disable:next large_tuple
    typealias Rig = (MacTranscriptionModel, FakePreferences, FakeInstaller, FakeSupervising)

    func make(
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
    /// Holds `startRecognizer()` until `releaseStart()`.
    var gateStart = false
    private(set) var startStarted = false
    private var startReleased = false

    func releaseStop() {
        stopReleased = true
    }

    func releaseStart() {
        startReleased = true
    }

    func startRecognizer() async {
        events.append("start")
        startStarted = true
        while gateStart, !startReleased {
            try? await Task.sleep(nanoseconds: 5_000_000)
        }
    }

    func stopRecognizer() async {
        events.append("stop")
        stopStarted = true
        while gateStop, !stopReleased {
            try? await Task.sleep(nanoseconds: 5_000_000)
        }
    }
}
