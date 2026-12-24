// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

import Combine
import Foundation
@testable import SottoWorkspace
import Supervisor
import XCTest

/// Shared rig and controllable fakes for the `MacTranscriptionModel` tests. The fakes gate with
/// continuations, never a sleep-poll, so the interleavings are deterministic: a test releases a
/// gate and the awaiting side resumes on the next main-actor turn.
@MainActor
class MacTranscriptionTestCase: XCTestCase {
    /// Waits until the model publishes `target`, driven by the phase publisher rather than a poll.
    func waitForPhase(_ model: MacTranscriptionModel, _ target: MacTranscriptionModel.Phase) async {
        if model.phase == target {
            return
        }
        for await phase in model.$phase.values where phase == target {
            return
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

/// A one-shot gate: `wait()` suspends until `open()`, and returns at once once open.
actor AsyncGate {
    private var isOpen = false
    private var waiters: [CheckedContinuation<Void, Never>] = []

    func open() {
        isOpen = true
        let resume = waiters
        waiters.removeAll()
        for waiter in resume {
            waiter.resume()
        }
    }

    func wait() async {
        if isOpen {
            return
        }
        await withCheckedContinuation { waiters.append($0) }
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
    /// Holds the first install until `release()`, then throws if cancelled, like a blocking unpack.
    let gated: Bool
    private(set) var cancelled = false

    private let startedGate = AsyncGate()
    private let releaseGate = AsyncGate()

    init(installed: Bool, failure: RecognizerInstallError?, blocking: Bool = false, gated: Bool = false) {
        self.installed = installed
        self.failure = failure
        self.blocking = blocking
        self.gated = gated
    }

    /// Awaits the first install reaching its body.
    func awaitStarted() async {
        await startedGate.wait()
    }

    /// Releases a gated install so it can see the cancellation and unwind.
    func release() {
        Task { await releaseGate.open() }
    }

    var isInstalled: Bool {
        installed
    }

    func install(progress: @Sendable (RecognizerInstallProgress) -> Void) async throws {
        installCalls += 1
        await startedGate.open()
        if gated, installCalls == 1 {
            await releaseGate.wait()
            try Task.checkCancellation()
        }
        if blocking {
            await withTaskCancellationHandler {
                await releaseGate.wait()
            } onCancel: {
                self.release()
            }
            cancelled = true
            try Task.checkCancellation()
            return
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

@MainActor
final class FakeSupervising: RecognizerSupervising {
    private(set) var events: [String] = []
    /// Holds `startRecognizer()` until `releaseStart()`.
    var gateStart = false
    /// Holds `stopRecognizer()` until `releaseStop()`.
    var gateStop = false
    /// Whether `startRecognizer()` reports the service up. False models a start that never got ready.
    var startSucceeds = true

    private var startReleased = false
    private var stopReleased = false
    private var startWaiters: [CheckedContinuation<Void, Never>] = []
    private var stopWaiters: [CheckedContinuation<Void, Never>] = []
    private var startEnteredWaiters: [(count: Int, continuation: CheckedContinuation<Void, Never>)] = []
    private var stopEnteredWaiters: [(count: Int, continuation: CheckedContinuation<Void, Never>)] = []
    private var startEntries = 0
    private var stopEntries = 0

    func releaseStart() {
        startReleased = true
        let resume = startWaiters
        startWaiters.removeAll()
        for waiter in resume {
            waiter.resume()
        }
    }

    func releaseStop() {
        stopReleased = true
        let resume = stopWaiters
        stopWaiters.removeAll()
        for waiter in resume {
            waiter.resume()
        }
    }

    /// Awaits the n-th `startRecognizer()` entering (1 by default).
    func awaitStartEntered(count: Int = 1) async {
        if startEntries >= count {
            return
        }
        await withCheckedContinuation { startEnteredWaiters.append((count, $0)) }
    }

    /// Awaits the n-th `stopRecognizer()` entering (1 by default).
    func awaitStopEntered(count: Int = 1) async {
        if stopEntries >= count {
            return
        }
        await withCheckedContinuation { stopEnteredWaiters.append((count, $0)) }
    }

    func startRecognizer() async -> Bool {
        events.append("start")
        startEntries += 1
        startEnteredWaiters.removeAll { entry in
            guard startEntries >= entry.count else { return false }
            entry.continuation.resume()
            return true
        }
        if gateStart, !startReleased {
            await withCheckedContinuation { startWaiters.append($0) }
        }
        return startSucceeds
    }

    func stopRecognizer() async {
        events.append("stop")
        stopEntries += 1
        stopEnteredWaiters.removeAll { entry in
            guard stopEntries >= entry.count else { return false }
            entry.continuation.resume()
            return true
        }
        if gateStop, !stopReleased {
            await withCheckedContinuation { stopWaiters.append($0) }
        }
    }
}
