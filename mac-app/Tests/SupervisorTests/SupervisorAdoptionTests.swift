// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

import Foundation
@testable import Supervisor
import XCTest

/// Cold boot at login (#124): launchd's GUI domain is on-demand-only, so a freshly bootstrapped
/// agent is loaded with no pid for a while. That is "starting", never "gone".
final class SupervisorColdBootTests: XCTestCase {
    func testColdBootPendingSpawnReachesRunningWithoutABootout() async {
        let tmp = URL(fileURLWithPath: NSTemporaryDirectory()).appendingPathComponent(UUID().uuidString)
        defer { try? FileManager.default.removeItem(at: tmp) }
        let fake = FakeLaunchctl()
        fake.spawnDelayPolls = 5
        let runner = LaunchdServiceRunner(
            trustedDirectories: [],
            launchAgentsDirectory: tmp.appendingPathComponent("LaunchAgents"),
            logDirectory: tmp.appendingPathComponent("Logs"),
            control: fake,
            sleep: { _ in }
        )
        let spec = ServiceSpec(service: .recognizer, executable: "/usr/bin/true", arguments: [])
        let supervisor = Supervisor(
            specs: [spec],
            runner: runner,
            probe: StubHealthProbe(healthy: true),
            sampler: FakeProcessSampler(),
            readinessAttempts: 20,
            readinessDelayNanoseconds: 0
        )

        let state = await supervisor.start(.recognizer)

        XCTAssertEqual(state, .running)
        XCTAssertTrue(fake.isLoaded(label: "com.doyled-it.sotto.recognizer"))
        XCTAssertEqual(fake.bootedOut, ["com.doyled-it.sotto.recognizer"], "only the pre-bootstrap bootout")
    }
}

private actor AdoptGate {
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

/// A runner whose first adopt is held in flight until released, then offers `handle`.
private final class GatedAdoptRunner: ServiceRunner, @unchecked Sendable {
    let entered = AdoptGate()
    let release = AdoptGate()
    let handle = FakeRunningService(processIdentifier: 777)
    private let lock = NSLock()
    private var adopts = 0
    private var launches = 0

    var launchCount: Int {
        lock.withLock { launches }
    }

    func adopt(_: ServiceSpec) async -> RunningService? {
        let number = lock.withLock { () -> Int in
            adopts += 1
            return adopts
        }
        guard number == 1 else {
            return nil
        }
        await entered.open()
        await release.wait()
        return handle
    }

    func launch(_: ServiceSpec) async throws -> RunningService {
        lock.withLock { launches += 1 }
        return FakeRunningService()
    }
}

final class SupervisorAdoptionTests: XCTestCase {
    private let healthURL = URL(string: "http://127.0.0.1:1/health")!
    private let clockNow = Date(timeIntervalSince1970: 1_800_000_000)
    private var directory: URL!

    override func setUpWithError() throws {
        directory = FileManager.default.temporaryDirectory
            .appendingPathComponent("adopt-\(UUID().uuidString)")
        try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
    }

    override func tearDownWithError() throws {
        try? FileManager.default.removeItem(at: directory)
    }

    private func spec(_ service: ManagedService) -> ServiceSpec {
        ServiceSpec(service: service, executable: "x", readiness: .http(healthURL))
    }

    private func makeSupervisor(
        _ runner: ServiceRunner,
        services: [ManagedService] = [.orchestrator],
        probe: HealthProbe = StubHealthProbe(healthy: true),
        sampler: ProcessSampler = FakeProcessSampler(),
        attempts: Int = 3,
        autobumpLock: AutobumpLock? = nil
    ) -> Supervisor {
        Supervisor(
            specs: services.map(spec),
            runner: runner,
            probe: probe,
            sampler: sampler,
            readinessAttempts: attempts,
            readinessDelayNanoseconds: 0,
            now: { [clockNow] in clockNow },
            autobumpLock: autobumpLock
        )
    }

    func testStartAdoptsARunningAdoptableAgentWithoutLaunching() async {
        let runner = FakeServiceRunner()
        let handle = FakeRunningService(processIdentifier: 555)
        runner.adoptable[.orchestrator] = handle
        let sampler = FakeProcessSampler(cpuSeconds: 1, residentBytes: 2)
        sampler.startDates[555] = clockNow.addingTimeInterval(-600)
        let supervisor = makeSupervisor(runner, sampler: sampler)

        let state = await supervisor.start(.orchestrator)

        XCTAssertEqual(state, .running)
        XCTAssertEqual(runner.launchCount, 0)
        XCTAssertEqual(handle.terminateCount, 0)
        XCTAssertEqual(sampler.sampledPIDs, [555])
        let uptime = await supervisor.telemetry(of: .orchestrator).uptime
        XCTAssertEqual(uptime, 600)
    }

    func testStartLaunchesWhenNothingIsAdoptable() async {
        let runner = FakeServiceRunner()
        let supervisor = makeSupervisor(runner)
        let state = await supervisor.start(.orchestrator)
        XCTAssertEqual(state, .running)
        XCTAssertEqual(runner.launchCount, 1)
        XCTAssertEqual(runner.adoptCount, 1)
    }

    func testTimeoutOfADurablePendingAgentKeepsItLoadedAndALaterHealthyTickPromotesIt() async {
        let runner = FakeServiceRunner()
        runner.launchDurable = true
        let probe = StubHealthProbe(healthy: false)
        let supervisor = makeSupervisor(runner, probe: probe)

        let state = await supervisor.start(.orchestrator)
        XCTAssertEqual(state, .failed)
        let handle = try? XCTUnwrap(runner.lastProcess(for: .orchestrator))
        XCTAssertEqual(handle?.terminateCount, 0)
        XCTAssertEqual(handle?.isLoaded, true)

        await supervisor.checkHealth()
        let stillFailed = await supervisor.state(of: .orchestrator)
        XCTAssertEqual(stillFailed, .failed)

        probe.healthy = true
        await supervisor.checkHealth()
        let recovered = await supervisor.state(of: .orchestrator)
        XCTAssertEqual(recovered, .running)
        XCTAssertEqual(runner.launchCount, 1)
        XCTAssertEqual(handle?.terminateCount, 0)
    }

    func testTimeoutOfANonDurableProcessStillTerminatesIt() async {
        let runner = FakeServiceRunner()
        let supervisor = makeSupervisor(runner, probe: StubHealthProbe(healthy: false))
        let state = await supervisor.start(.orchestrator)
        XCTAssertEqual(state, .failed)
        XCTAssertEqual(runner.lastProcess(for: .orchestrator)?.terminateCount, 1)
    }

    func testTickAdoptsRunningAgentsForEveryService() async {
        for service in [ManagedService.orchestrator, .sidecar, .ollama] {
            let runner = FakeServiceRunner()
            let handle = FakeRunningService(processIdentifier: 321)
            runner.adoptable[service] = handle
            let sampler = FakeProcessSampler(cpuSeconds: 1, residentBytes: 2)
            let supervisor = makeSupervisor(runner, services: [service], sampler: sampler)

            await supervisor.checkHealth()

            let state = await supervisor.state(of: service)
            XCTAssertEqual(state, .running, "\(service)")
            XCTAssertEqual(runner.launchCount, 0)
            XCTAssertEqual(handle.terminateCount, 0)
            XCTAssertEqual(Set(sampler.sampledPIDs), [321], "\(service)")
        }
    }

    func testTheAdoptingTickProbesAndSamplesOnceNotTwice() async {
        let runner = FakeServiceRunner()
        runner.adoptable[.orchestrator] = FakeRunningService(processIdentifier: 321)
        let probe = StubHealthProbe(healthy: true)
        let sampler = FakeProcessSampler(cpuSeconds: 1, residentBytes: 2)
        let supervisor = makeSupervisor(runner, probe: probe, sampler: sampler)

        await supervisor.checkHealth()

        XCTAssertEqual(probe.calls, 1, "the main loop must not re-probe a service this tick just adopted")
        XCTAssertEqual(sampler.sampledPIDs, [321], "one sample, not a second near-zero-interval reading")
        await supervisor.checkHealth()
        XCTAssertEqual(probe.calls, 2, "the next tick probes it as usual")
    }

    func testTickDoesNotAdoptOllamaWhileAutobumpHoldsIt() async throws {
        let formatter = ISO8601DateFormatter()
        let deadline = formatter.string(from: clockNow.addingTimeInterval(3600))
        let body = #"{"pid": 4242, "start_time": "1", "phase": "window", "deadline": "\#(deadline)"}"#
        try body.write(to: directory.appendingPathComponent("run.lock"), atomically: true, encoding: .utf8)
        let instant = clockNow
        let lock = AutobumpLock(
            stateDirectory: directory,
            now: { instant },
            isProcessAlive: { $0 == 4242 },
            processStartTime: { _ in "1" },
            log: { _ in }
        )
        let runner = FakeServiceRunner()
        runner.adoptable[.ollama] = FakeRunningService()
        let supervisor = makeSupervisor(runner, services: [.ollama], autobumpLock: lock)

        await supervisor.checkHealth()
        _ = await supervisor.start(.ollama)

        let state = await supervisor.state(of: .ollama)
        XCTAssertEqual(state, .heldByAutobump)
        XCTAssertEqual(runner.adoptCount, 0)
        XCTAssertEqual(runner.launchCount, 0)
    }

    func testTickDoesNotAdoptWhileTheProbeIsUnhealthy() async {
        let runner = FakeServiceRunner()
        let handle = FakeRunningService()
        runner.adoptable[.orchestrator] = handle
        let supervisor = makeSupervisor(runner, probe: StubHealthProbe(healthy: false))

        await supervisor.checkHealth()

        let state = await supervisor.state(of: .orchestrator)
        XCTAssertEqual(state, .stopped)
        XCTAssertEqual(handle.terminateCount, 0)
        XCTAssertEqual(runner.launchCount, 0)
    }

    func testAnOperatorStopIsNotAdoptedBackButALaterStartWorks() async {
        let runner = FakeServiceRunner()
        runner.adoptable[.orchestrator] = FakeRunningService()
        let supervisor = makeSupervisor(runner)
        await supervisor.checkHealth()
        await supervisor.stop(.orchestrator)
        runner.adoptable[.orchestrator] = FakeRunningService()

        await supervisor.checkHealth()
        let stopped = await supervisor.state(of: .orchestrator)
        XCTAssertEqual(stopped, .stopped)

        let started = await supervisor.start(.orchestrator)
        XCTAssertEqual(started, .running)
    }

    func testStartAllAfterTickAdoptionDoesNotRebootAHealthyService() async {
        let runner = FakeServiceRunner()
        let handle = FakeRunningService()
        runner.adoptable[.orchestrator] = handle
        let supervisor = makeSupervisor(runner)
        await supervisor.checkHealth()
        let adoptsAfterTick = runner.adoptCount

        await supervisor.startAll()

        XCTAssertEqual(runner.launchCount, 0)
        XCTAssertEqual(handle.terminateCount, 0)
        XCTAssertEqual(runner.adoptCount, adoptsAfterTick)
    }

    func testAnAdoptInFlightDoesNotOverwriteANewerStart() async {
        let runner = GatedAdoptRunner()
        let supervisor = makeSupervisor(runner)
        let tick = Task { await supervisor.checkHealth() }
        await runner.entered.wait()

        let started = await supervisor.start(.orchestrator)
        XCTAssertEqual(started, .running)
        await runner.release.open()
        await tick.value

        let state = await supervisor.state(of: .orchestrator)
        XCTAssertEqual(state, .running)
        XCTAssertEqual(runner.handle.terminateCount, 0, "a stale adopt must not take over or kill anything")
    }

    func testAnAdoptInFlightDoesNotResurrectAServiceTheOperatorJustStopped() async {
        let runner = GatedAdoptRunner()
        let supervisor = makeSupervisor(runner)
        let tick = Task { await supervisor.checkHealth() }
        await runner.entered.wait()

        await supervisor.stop(.orchestrator)
        await runner.release.open()
        await tick.value

        let state = await supervisor.state(of: .orchestrator)
        XCTAssertEqual(state, .stopped)
    }
}
