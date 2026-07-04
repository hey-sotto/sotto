// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import Foundation
@testable import Supervisor

// Test doubles shared across the Supervisor test cases. They are `internal` (not
// `private`) so they can be used from any file in this test target.

enum FakeRunnerError: Error {
    case launchFailed
}

final class FakeRunningService: RunningService, @unchecked Sendable {
    private(set) var isRunning: Bool
    private(set) var terminateCount = 0

    init(isRunning: Bool = true) {
        self.isRunning = isRunning
    }

    func terminate() {
        terminateCount += 1
        isRunning = false
    }

    func simulateCrash() {
        isRunning = false
    }
}

final class FakeServiceRunner: ServiceRunner, @unchecked Sendable {
    private(set) var launchCount = 0
    private(set) var launched: [ManagedService] = []
    var throwOnLaunch = false

    private var processes: [ManagedService: FakeRunningService] = [:]

    func launch(_ spec: ServiceSpec) throws -> RunningService {
        if throwOnLaunch {
            throw FakeRunnerError.launchFailed
        }
        launchCount += 1
        launched.append(spec.service)
        let process = FakeRunningService()
        processes[spec.service] = process
        return process
    }

    func lastProcess(for service: ManagedService) -> FakeRunningService? {
        processes[service]
    }
}

final class StubHealthProbe: HealthProbe, @unchecked Sendable {
    var healthy: Bool
    private(set) var calls = 0

    init(healthy: Bool = true) {
        self.healthy = healthy
    }

    func isHealthy(_ url: URL) async -> Bool {
        _ = url
        calls += 1
        return healthy
    }
}

/// A probe that parks every call until the test releases it in FIFO order.
///
/// This makes an actor-reentrancy interleaving deterministic: the test can suspend
/// each in-flight start on its readiness probe, confirm both are parked, then resume
/// them in a chosen order with chosen results.
actor ParkingHealthProbe: HealthProbe {
    private var parked: [CheckedContinuation<Bool, Never>] = []
    private var calls = 0

    func isHealthy(_ url: URL) async -> Bool {
        _ = url
        calls += 1
        return await withCheckedContinuation { continuation in
            parked.append(continuation)
        }
    }

    func callCount() -> Int {
        calls
    }

    func release(_ result: Bool) {
        guard !parked.isEmpty else {
            return
        }
        parked.removeFirst().resume(returning: result)
    }
}

final class SequencedHealthProbe: HealthProbe, @unchecked Sendable {
    private let results: [Bool]
    private var index = 0

    init(_ results: [Bool]) {
        self.results = results
    }

    func isHealthy(_ url: URL) async -> Bool {
        _ = url
        defer { index += 1 }
        if index < results.count {
            return results[index]
        }
        return results.last ?? false
    }
}
