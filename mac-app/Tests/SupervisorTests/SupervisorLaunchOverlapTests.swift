// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

import Foundation
@testable import Supervisor
import XCTest

/// A one-shot gate: `wait()` suspends until `open()`.
private actor Gate {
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

/// A runner whose first launch is held in flight (like a launchd relaunch waiting for the old
/// process to exit) until `release` opens. Later launches return at once.
private final class GatedRunner: ServiceRunner, @unchecked Sendable {
    let entered = Gate()
    let release = Gate()
    private let lock = NSLock()
    private var launches = 0
    private var handed: [FakeRunningService] = []

    var processes: [FakeRunningService] {
        lock.withLock { handed }
    }

    func launch(_: ServiceSpec) async throws -> RunningService {
        let process = FakeRunningService()
        let number = lock.withLock { () -> Int in
            launches += 1
            handed.append(process)
            return launches
        }
        if number == 1 {
            await entered.open()
            await release.wait()
        }
        return process
    }
}

/// A launch is an `await` on the supervisor actor, so a slow relaunch never freezes the actor, and
/// a stop or a newer start that arrives during it wins over the launch still in flight.
final class SupervisorLaunchOverlapTests: XCTestCase {
    private func makeSupervisor(_ runner: ServiceRunner) -> Supervisor {
        Supervisor(
            runner: runner,
            probe: StubHealthProbe(healthy: true),
            readinessAttempts: 3,
            readinessDelayNanoseconds: 0
        )
    }

    func testTheSupervisorAnswersWhileALaunchIsInFlight() async {
        let runner = GatedRunner()
        let supervisor = makeSupervisor(runner)
        let start = Task { await supervisor.start(.orchestrator) }
        await runner.entered.wait()

        let during = await supervisor.state(of: .orchestrator)
        XCTAssertEqual(during, .starting)

        await runner.release.open()
        await start.value
        let after = await supervisor.state(of: .orchestrator)
        XCTAssertEqual(after, .running)
    }

    func testAStopDuringALaunchTearsTheLateAgentDown() async {
        let runner = GatedRunner()
        let supervisor = makeSupervisor(runner)
        let start = Task { await supervisor.start(.orchestrator) }
        await runner.entered.wait()

        await supervisor.stop(.orchestrator)
        await runner.release.open()
        await start.value

        let state = await supervisor.state(of: .orchestrator)
        XCTAssertEqual(state, .stopped)
        XCTAssertEqual(runner.processes.first?.terminateCount, 1, "the stopped service's agent must not be left loaded")
    }

    func testANewerStartDuringALaunchWinsAndTheOldLaunchLeavesItAlone() async {
        let runner = GatedRunner()
        let supervisor = makeSupervisor(runner)
        let first = Task { await supervisor.start(.orchestrator) }
        await runner.entered.wait()

        await supervisor.stop(.orchestrator)
        await supervisor.start(.orchestrator)
        await runner.release.open()
        await first.value

        let state = await supervisor.state(of: .orchestrator)
        XCTAssertEqual(state, .running)
        XCTAssertEqual(runner.processes.count, 2)
        XCTAssertEqual(runner.processes[0].terminateCount, 0, "the newer launch owns the label")
        XCTAssertEqual(runner.processes[1].terminateCount, 0)
    }
}
