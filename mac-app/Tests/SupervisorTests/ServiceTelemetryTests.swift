// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

@testable import Supervisor
import XCTest

/// Tests for per-service process telemetry: CPU, resident memory, uptime, restarts.
///
/// The sampler and the clock are both injected, so none of this needs a real child
/// process or real elapsed time.
final class ServiceTelemetryTests: XCTestCase {
    private let epoch = Date(timeIntervalSince1970: 1_800_000_000)

    func testStoppedServiceReportsNoTelemetry() async {
        let supervisor = makeSupervisor(clock: TestClock(now: epoch), sampler: FakeProcessSampler())

        let telemetry = await supervisor.telemetry(of: .ollama)

        XCTAssertNil(telemetry.cpuPercent)
        XCTAssertNil(telemetry.residentBytes)
        XCTAssertNil(telemetry.uptime)
        XCTAssertEqual(telemetry.restarts, 0)
    }

    func testUptimeCountsFromTheLaunchInstant() async {
        let clock = TestClock(now: epoch)
        let supervisor = makeSupervisor(clock: clock, sampler: FakeProcessSampler(cpuSeconds: 0, residentBytes: 1))

        await supervisor.start(.ollama)
        clock.advance(by: 90)

        let telemetry = await supervisor.telemetry(of: .ollama)
        XCTAssertEqual(telemetry.uptime ?? 0, 90, accuracy: 0.001)
    }

    func testResidentMemoryComesFromTheFirstSample() async {
        let clock = TestClock(now: epoch)
        let sampler = FakeProcessSampler(cpuSeconds: 1, residentBytes: 512 * 1024 * 1024)
        let supervisor = makeSupervisor(clock: clock, sampler: sampler)

        await supervisor.start(.ollama)

        let telemetry = await supervisor.telemetry(of: .ollama)
        XCTAssertEqual(telemetry.residentBytes, 512 * 1024 * 1024)
        XCTAssertNil(telemetry.cpuPercent, "one sample cannot yield a rate")
    }

    func testCPUPercentIsTheDeltaBetweenTwoSamples() async {
        // CPU time is cumulative, so a percentage only exists between two samples:
        // 1.5 CPU-seconds burned over 10 wall-clock seconds is 15%.
        let clock = TestClock(now: epoch)
        let sampler = FakeProcessSampler(cpuSeconds: 1, residentBytes: 1024)
        let supervisor = makeSupervisor(clock: clock, sampler: sampler)
        await supervisor.start(.ollama)

        clock.advance(by: 10)
        sampler.cpuSeconds = 2.5
        sampler.residentBytes = 2048
        await supervisor.checkHealth()

        let telemetry = await supervisor.telemetry(of: .ollama)
        XCTAssertEqual(telemetry.cpuPercent ?? 0, 15, accuracy: 0.001)
        XCTAssertEqual(telemetry.residentBytes, 2048)
    }

    func testCPUPercentCanExceedOneHundredOnMultipleCores() async {
        // A service using three cores flat out is 300%, the same way `top` reports it.
        // Clamping to 100 here would hide the model engine's actual appetite.
        let clock = TestClock(now: epoch)
        let sampler = FakeProcessSampler(cpuSeconds: 0, residentBytes: 1024)
        let supervisor = makeSupervisor(clock: clock, sampler: sampler)
        await supervisor.start(.ollama)

        clock.advance(by: 2)
        sampler.cpuSeconds = 6
        await supervisor.checkHealth()

        let telemetry = await supervisor.telemetry(of: .ollama)
        XCTAssertEqual(telemetry.cpuPercent ?? 0, 300, accuracy: 0.001)
    }

    func testStoppingAServiceClearsItsTelemetry() async {
        let clock = TestClock(now: epoch)
        let supervisor = makeSupervisor(clock: clock, sampler: FakeProcessSampler(cpuSeconds: 1, residentBytes: 1024))
        await supervisor.start(.ollama)

        await supervisor.stop(.ollama)

        let telemetry = await supervisor.telemetry(of: .ollama)
        XCTAssertNil(telemetry.uptime, "a stopped service has no uptime")
        XCTAssertNil(telemetry.residentBytes)
        XCTAssertNil(telemetry.cpuPercent)
    }

    func testUptimeRestartsWithTheProcess() async {
        // An automatic restart is a new process, so its uptime starts over. Carrying the
        // old start instant forward would hide the very crash the operator is chasing.
        let clock = TestClock(now: epoch)
        let runner = FakeServiceRunner()
        let supervisor = makeSupervisor(
            clock: clock,
            sampler: FakeProcessSampler(cpuSeconds: 0, residentBytes: 1024),
            runner: runner
        )
        await supervisor.start(.ollama)

        clock.advance(by: 300)
        runner.lastProcess(for: .ollama)?.simulateCrash()
        await supervisor.checkHealth()
        clock.advance(by: 5)

        let telemetry = await supervisor.telemetry(of: .ollama)
        XCTAssertEqual(telemetry.restarts, 1)
        XCTAssertEqual(telemetry.uptime ?? 0, 5, accuracy: 0.001)
    }

    func testRestartCountIsSurfacedAlongsideTheLiveNumbers() async {
        // The restart count is the one telemetry value that outlives the process: it is
        // what tells an operator a service is flapping rather than merely busy.
        let clock = TestClock(now: epoch)
        let runner = FakeServiceRunner()
        let supervisor = makeSupervisor(
            clock: clock,
            sampler: FakeProcessSampler(cpuSeconds: 0, residentBytes: 1024),
            runner: runner
        )
        await supervisor.start(.ollama)

        for _ in 0 ..< 2 {
            runner.lastProcess(for: .ollama)?.simulateCrash()
            await supervisor.checkHealth()
        }

        let telemetry = await supervisor.telemetry(of: .ollama)
        XCTAssertEqual(telemetry.restarts, 2)
    }

    func testTheSurfacedRestartCountSurvivesAHealthyTick() async {
        // The restart budget resets on every healthy tick, because it counts CONSECUTIVE
        // failures. The displayed count must not: a service that crashes once an hour and
        // recovers would otherwise read "none" forever, which is exactly the flapping the
        // field exists to expose.
        let clock = TestClock(now: epoch)
        let runner = FakeServiceRunner()
        let supervisor = makeSupervisor(
            clock: clock,
            sampler: FakeProcessSampler(cpuSeconds: 0, residentBytes: 1024),
            runner: runner
        )
        await supervisor.start(.ollama)

        runner.lastProcess(for: .ollama)?.simulateCrash()
        await supervisor.checkHealth() // restarts it
        await supervisor.checkHealth() // healthy: the budget resets

        let telemetry = await supervisor.telemetry(of: .ollama)
        XCTAssertEqual(telemetry.restarts, 1)
        let budget = await supervisor.restartCount(of: .ollama)
        XCTAssertEqual(budget, 0, "the consecutive-failure budget still resets")
    }

    func testAnOperatorRestartClearsTheDisplayedCount() async {
        // The count is "restarts since the last operator action", so deliberately
        // restarting a service is the reset: the operator now owns the new baseline.
        let clock = TestClock(now: epoch)
        let runner = FakeServiceRunner()
        let supervisor = makeSupervisor(
            clock: clock,
            sampler: FakeProcessSampler(cpuSeconds: 0, residentBytes: 1024),
            runner: runner
        )
        await supervisor.start(.ollama)
        runner.lastProcess(for: .ollama)?.simulateCrash()
        await supervisor.checkHealth()

        await supervisor.restart(.ollama)

        let telemetry = await supervisor.telemetry(of: .ollama)
        XCTAssertEqual(telemetry.restarts, 0)
    }

    func testTelemetrySurvivesASamplerThatCannotReadTheProcess() async {
        // proc_pid_rusage fails for a process that exited between the liveness check and
        // the sample. That must degrade to "unknown", never to a wrong number.
        let clock = TestClock(now: epoch)
        let sampler = FakeProcessSampler()
        let supervisor = makeSupervisor(clock: clock, sampler: sampler)

        await supervisor.start(.ollama)

        let telemetry = await supervisor.telemetry(of: .ollama)
        XCTAssertNil(telemetry.cpuPercent)
        XCTAssertNil(telemetry.residentBytes)
        XCTAssertNotNil(telemetry.uptime, "uptime is the supervisor's own bookkeeping")
    }

    // MARK: - Fleet aggregation

    func testFleetTotalsSumTheKnownNumbers() {
        let fleet = FleetTelemetry(summarizing: [
            ServiceTelemetry(cpuPercent: 12, residentBytes: 1000, uptime: 30, restarts: 1),
            ServiceTelemetry(cpuPercent: 8, residentBytes: 2000, uptime: 60, restarts: 2),
        ])

        XCTAssertEqual(fleet.cpuPercent ?? 0, 20, accuracy: 0.001)
        XCTAssertEqual(fleet.residentBytes, 3000)
        XCTAssertEqual(fleet.restarts, 3)
    }

    func testFleetTotalsIgnoreUnknownsRatherThanCountingThemAsZero() {
        // A stopped service contributes nothing; it must not drag the total down to a
        // number that reads as "measured and low".
        let fleet = FleetTelemetry(summarizing: [
            ServiceTelemetry(cpuPercent: 12, residentBytes: 1000, uptime: 30, restarts: 0),
            ServiceTelemetry(cpuPercent: nil, residentBytes: nil, uptime: nil, restarts: 0),
        ])

        XCTAssertEqual(fleet.cpuPercent ?? 0, 12, accuracy: 0.001)
        XCTAssertEqual(fleet.residentBytes, 1000)
    }

    func testFleetTotalsAreUnknownWhenNothingIsMeasured() {
        let fleet = FleetTelemetry(summarizing: [
            ServiceTelemetry(cpuPercent: nil, residentBytes: nil, uptime: nil, restarts: 4),
        ])

        XCTAssertNil(fleet.cpuPercent)
        XCTAssertNil(fleet.residentBytes)
        XCTAssertEqual(fleet.restarts, 4)
    }

    // MARK: - Helpers

    /// A supervisor over a single Ollama spec with everything injectable pinned.
    private func makeSupervisor(
        clock: TestClock,
        sampler: FakeProcessSampler,
        runner: FakeServiceRunner = FakeServiceRunner()
    ) -> Supervisor {
        Supervisor(
            specs: [ServiceSpec(service: .ollama, executable: "ollama")],
            runner: runner,
            probe: StubHealthProbe(),
            sampler: sampler,
            readinessAttempts: 1,
            readinessDelayNanoseconds: 0,
            now: { clock.instant() }
        )
    }
}
