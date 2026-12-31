// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

import Foundation
@testable import Supervisor

// Test doubles shared across the Supervisor test cases. They are `internal` (not
// `private`) so they can be used from any file in this test target.

enum FakeRunnerError: Error {
    case launchFailed
}

final class FakeRunningService: RunningService, @unchecked Sendable {
    private var alive: Bool
    private var pendingPolls: Int
    private(set) var isLoaded: Bool
    private(set) var terminateCount = 0
    let processIdentifier: Int32
    let isDurable: Bool

    /// `isRunning` reads false (loaded, no pid yet) for the first `runningAfterPolls` reads.
    init(
        isRunning: Bool = true,
        processIdentifier: Int32 = 4242,
        isDurable: Bool = false,
        runningAfterPolls: Int = 0
    ) {
        alive = isRunning || runningAfterPolls > 0
        isLoaded = alive
        pendingPolls = runningAfterPolls
        self.processIdentifier = processIdentifier
        self.isDurable = isDurable
    }

    var isRunning: Bool {
        if pendingPolls > 0 {
            pendingPolls -= 1
            return false
        }
        return alive
    }

    func terminate() {
        terminateCount += 1
        alive = false
        isLoaded = false
    }

    func simulateCrash() {
        alive = false
        isLoaded = false
    }
}

final class FakeServiceRunner: ServiceRunner, @unchecked Sendable {
    private(set) var launchCount = 0
    private(set) var launched: [ManagedService] = []
    private(set) var adoptCount = 0
    var throwOnLaunch = false
    /// Handles `adopt` offers, by service. A service with none is not adoptable.
    var adoptable: [ManagedService: FakeRunningService] = [:]
    /// Launched handles are durable (launchd-like) and read not running for this many polls.
    var launchDurable = false
    var launchRunningAfterPolls = 0

    private var processes: [ManagedService: FakeRunningService] = [:]
    private var specs: [ManagedService: ServiceSpec] = [:]

    func adopt(_ spec: ServiceSpec) async -> RunningService? {
        adoptCount += 1
        return adoptable[spec.service]
    }

    func launch(_ spec: ServiceSpec) throws -> RunningService {
        if throwOnLaunch {
            throw FakeRunnerError.launchFailed
        }
        launchCount += 1
        launched.append(spec.service)
        specs[spec.service] = spec
        let process = FakeRunningService(isDurable: launchDurable, runningAfterPolls: launchRunningAfterPolls)
        processes[spec.service] = process
        return process
    }

    func lastProcess(for service: ManagedService) -> FakeRunningService? {
        processes[service]
    }

    /// The spec the last launch of a service actually ran with, so a test can prove a
    /// reconfiguration reached the process rather than only the supervisor's table.
    func lastSpec(for service: ManagedService) -> ServiceSpec? {
        specs[service]
    }
}

final class StubHealthProbe: HealthProbe, @unchecked Sendable {
    var healthy: Bool
    private(set) var calls = 0
    private(set) var checks: [ReadinessCheck] = []

    init(healthy: Bool = true) {
        self.healthy = healthy
    }

    func isHealthy(_ check: ReadinessCheck) async -> Bool {
        calls += 1
        checks.append(check)
        return healthy
    }
}

/// A sidecar status reader that answers from a fixed value and records what it was asked.
final class FakeSidecarStatusReader: SidecarStatusReading, @unchecked Sendable {
    private let bound: Bool
    private(set) var paths: [String] = []

    var calls: Int {
        paths.count
    }

    init(bound: Bool) {
        self.bound = bound
    }

    func isBound(socketPath: String) async -> Bool {
        paths.append(socketPath)
        return bound
    }
}

/// A process sampler that answers every pid from one mutable pair of values, or with
/// nil (the "cannot read this process" case) when none is set.
final class FakeProcessSampler: ProcessSampler, @unchecked Sendable {
    var cpuSeconds: TimeInterval?
    var residentBytes: UInt64?
    private(set) var sampledPIDs: [Int32] = []
    /// Start dates by pid, for `startDate(pid:)`.
    var startDates: [Int32: Date] = [:]

    init(cpuSeconds: TimeInterval? = nil, residentBytes: UInt64? = nil) {
        self.cpuSeconds = cpuSeconds
        self.residentBytes = residentBytes
    }

    func startDate(pid: Int32) -> Date? {
        startDates[pid]
    }

    func sample(pid: Int32) -> ProcessSample? {
        sampledPIDs.append(pid)
        guard let cpuSeconds, let residentBytes else {
            return nil
        }
        return ProcessSample(cpuSeconds: cpuSeconds, residentBytes: residentBytes)
    }
}

/// A hand-wound clock, so uptime and CPU rates are asserted without waiting.
final class TestClock: @unchecked Sendable {
    private let lock = NSLock()
    private var current: Date

    init(now: Date) {
        current = now
    }

    func instant() -> Date {
        lock.lock()
        defer { lock.unlock() }
        return current
    }

    func advance(by interval: TimeInterval) {
        lock.lock()
        defer { lock.unlock() }
        current = current.addingTimeInterval(interval)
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

    func isHealthy(_ check: ReadinessCheck) async -> Bool {
        _ = check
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

/// A fake orchestrator lock control plane: records the calls and lets a test choose the
/// outcome, so `LockController` runs with no network.
final class FakeLockControl: LockControl, @unchecked Sendable {
    private(set) var lockCalls = 0
    private(set) var unlockedKeys: [String?] = []
    var lockError: Error?
    var unlockError: Error?
    var readiness: LockState = .unknown

    func lock() async throws {
        lockCalls += 1
        if let lockError {
            throw lockError
        }
    }

    func unlock(key: String?) async throws {
        unlockedKeys.append(key)
        if let unlockError {
            throw unlockError
        }
    }

    func readiness() async -> LockState {
        readiness
    }
}

final class SequencedHealthProbe: HealthProbe, @unchecked Sendable {
    private let results: [Bool]
    private var index = 0

    init(_ results: [Bool]) {
        self.results = results
    }

    func isHealthy(_ check: ReadinessCheck) async -> Bool {
        _ = check
        defer { index += 1 }
        if index < results.count {
            return results[index]
        }
        return results.last ?? false
    }
}
