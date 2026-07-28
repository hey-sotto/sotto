// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

@testable import Supervisor
import XCTest

final class SupervisorTests: XCTestCase {
    func testDefaultSupervisorTracksOnlyTheRequiredServices() async {
        // The appliance's required fleet is the orchestrator, the sidecar, and Ollama.
        // On-device STT/TTS is canonical (#242), so the Mac speech services are optional
        // and not launched by default; the supervisor does not manage them.
        let supervisor = Supervisor()
        let services = await supervisor.services
        XCTAssertEqual(Set(services), Set(ManagedService.requiredServices))
        XCTAssertTrue(services.contains(.ollama))
        XCTAssertTrue(services.contains(.orchestrator))
        XCTAssertTrue(services.contains(.sidecar))
        XCTAssertFalse(services.contains(.kokoro))
        XCTAssertFalse(services.contains(.parakeet))
    }

    func testServicesStartStopped() async {
        let supervisor = Supervisor()
        let services = await supervisor.services
        for service in services {
            let state = await supervisor.state(of: service)
            XCTAssertEqual(state, .stopped)
        }
    }

    func testDefaultFleetIsHealthyWithoutTheOptionalSpeechServices() async {
        // The whole default fleet running is a healthy appliance even though no speech
        // service is present: absence of an optional service is not degraded or failed.
        let runner = FakeServiceRunner()
        let probe = StubHealthProbe(healthy: true)
        let supervisor = makeSupervisor(runner: runner, probe: probe)

        await supervisor.startAll()

        let managed = await supervisor.services
        let states = await withTaskGroup(of: ServiceState.self) { group -> [ServiceState] in
            for service in managed {
                group.addTask { await supervisor.state(of: service) }
            }
            var collected: [ServiceState] = []
            for await state in group {
                collected.append(state)
            }
            return collected
        }
        XCTAssertEqual(SupervisorHealth.summarize(states), .healthy)
    }

    func testStartMarksAHealthyServiceRunning() async {
        let runner = FakeServiceRunner()
        let probe = StubHealthProbe(healthy: true)
        let supervisor = makeSupervisor(runner: runner, probe: probe)

        await supervisor.start(.ollama)

        let state = await supervisor.state(of: .ollama)
        XCTAssertEqual(state, .running)
        XCTAssertEqual(runner.launchCount, 1)
    }

    func testStartFailsWhenTheHealthProbeNeverPasses() async {
        let runner = FakeServiceRunner()
        let probe = StubHealthProbe(healthy: false)
        let supervisor = makeSupervisor(runner: runner, probe: probe, readinessAttempts: 3)

        await supervisor.start(.ollama)

        let state = await supervisor.state(of: .ollama)
        XCTAssertEqual(state, .failed)
        // The doomed process is torn down rather than leaked.
        XCTAssertEqual(runner.lastProcess(for: .ollama)?.terminateCount, 1)
    }

    func testLivenessOnlyServiceRunsWithoutAProbe() async {
        // Every default spec now carries a real readiness check, but `.liveness` remains
        // available for an operator-defined spec with no readiness surface at all: an
        // alive process is running, and the probe is never consulted.
        let runner = FakeServiceRunner()
        let probe = StubHealthProbe(healthy: false)
        let supervisor = makeSupervisor(
            runner: runner,
            probe: probe,
            specs: [ServiceSpec(service: .sidecar, executable: "sotto-sidecar")]
        )

        await supervisor.start(.sidecar)

        let state = await supervisor.state(of: .sidecar)
        XCTAssertEqual(state, .running)
        XCTAssertEqual(probe.calls, 0)
    }

    func testStartFailsWhenTheLaunchThrows() async {
        let runner = FakeServiceRunner()
        runner.throwOnLaunch = true
        let supervisor = makeSupervisor(runner: runner, probe: StubHealthProbe())

        await supervisor.start(.ollama)

        let state = await supervisor.state(of: .ollama)
        XCTAssertEqual(state, .failed)
        XCTAssertEqual(runner.launchCount, 0)
    }

    func testStopTerminatesTheProcessAndResetsState() async {
        let runner = FakeServiceRunner()
        let supervisor = makeSupervisor(runner: runner, probe: StubHealthProbe(healthy: true))
        await supervisor.start(.ollama)

        await supervisor.stop(.ollama)

        let state = await supervisor.state(of: .ollama)
        XCTAssertEqual(state, .stopped)
        XCTAssertEqual(runner.lastProcess(for: .ollama)?.terminateCount, 1)
    }

    func testHealthCheckRestartsACrashedService() async {
        let runner = FakeServiceRunner()
        let probe = StubHealthProbe(healthy: true)
        let supervisor = makeSupervisor(runner: runner, probe: probe)
        await supervisor.start(.ollama)
        // The engine process dies out from under the supervisor.
        runner.lastProcess(for: .ollama)?.simulateCrash()

        await supervisor.checkHealth()

        let state = await supervisor.state(of: .ollama)
        XCTAssertEqual(state, .running)
        XCTAssertEqual(runner.launchCount, 2)
        let restarts = await supervisor.restartCount(of: .ollama)
        XCTAssertEqual(restarts, 1)
    }

    func testHealthCheckGivesUpAfterTheRestartBudget() async {
        let runner = FakeServiceRunner()
        // Ready at every start, unhealthy at every monitor tick: a flapping service.
        let probe = SequencedHealthProbe([true, false, true, false, true, false])
        let supervisor = makeSupervisor(runner: runner, probe: probe, maxRestarts: 2)
        await supervisor.start(.ollama)

        await supervisor.checkHealth() // restart 1
        await supervisor.checkHealth() // restart 2
        await supervisor.checkHealth() // budget exhausted

        let state = await supervisor.state(of: .ollama)
        XCTAssertEqual(state, .failed)
        let restarts = await supervisor.restartCount(of: .ollama)
        XCTAssertEqual(restarts, 2)
    }

    func testHealthyTickResetsTheRestartBudget() async {
        let runner = FakeServiceRunner()
        let probe = StubHealthProbe(healthy: true)
        let supervisor = makeSupervisor(runner: runner, probe: probe)
        await supervisor.start(.ollama)

        // One crash spends a restart, then the service comes back healthy.
        runner.lastProcess(for: .ollama)?.simulateCrash()
        await supervisor.checkHealth()
        let afterRestart = await supervisor.restartCount(of: .ollama)
        XCTAssertEqual(afterRestart, 1)

        // A subsequent healthy tick clears the budget so the count tracks
        // consecutive failures, not lifetime restarts.
        await supervisor.checkHealth()
        let afterRecovery = await supervisor.restartCount(of: .ollama)
        XCTAssertEqual(afterRecovery, 0)
        let state = await supervisor.state(of: .ollama)
        XCTAssertEqual(state, .running)
    }

    func testRestartTearsDownAndRelaunchesARunningService() async {
        let runner = FakeServiceRunner()
        let probe = StubHealthProbe(healthy: true)
        let supervisor = makeSupervisor(runner: runner, probe: probe)
        await supervisor.start(.ollama)
        let original = runner.lastProcess(for: .ollama)

        await supervisor.restart(.ollama)

        // The old process is torn down and a fresh one is launched.
        XCTAssertEqual(original?.terminateCount, 1)
        XCTAssertEqual(runner.launchCount, 2)
        let state = await supervisor.state(of: .ollama)
        XCTAssertEqual(state, .running)
    }

    func testRestartStartsAStoppedService() async {
        let runner = FakeServiceRunner()
        let supervisor = makeSupervisor(runner: runner, probe: StubHealthProbe(healthy: true))

        await supervisor.restart(.ollama)

        let state = await supervisor.state(of: .ollama)
        XCTAssertEqual(state, .running)
        XCTAssertEqual(runner.launchCount, 1)
    }

    func testRestartResetsTheRestartBudget() async {
        let runner = FakeServiceRunner()
        let probe = StubHealthProbe(healthy: true)
        let supervisor = makeSupervisor(runner: runner, probe: probe)
        await supervisor.start(.ollama)

        // Spend a restart via a crash-driven monitor tick.
        runner.lastProcess(for: .ollama)?.simulateCrash()
        await supervisor.checkHealth()
        let spent = await supervisor.restartCount(of: .ollama)
        XCTAssertEqual(spent, 1)

        // An operator restart is a clean slate: the budget resets.
        await supervisor.restart(.ollama)
        let afterRestart = await supervisor.restartCount(of: .ollama)
        XCTAssertEqual(afterRestart, 0)
        let state = await supervisor.state(of: .ollama)
        XCTAssertEqual(state, .running)
    }

    func testStaleInFlightStartDoesNotClobberAConcurrentRestart() async {
        // Reentrancy hazard: an operator taps Start, then Restart while the first
        // start is still awaiting readiness. The stale first start must not finalize
        // state against, or orphan, the process the restart launched.
        let runner = FakeServiceRunner()
        let probe = ParkingHealthProbe()
        let supervisor = makeSupervisor(runner: runner, probe: probe, readinessAttempts: 1)

        let firstStart = Task { await supervisor.start(.ollama) }
        await waitForProbeCalls(probe, toReach: 1) // first start parked on its probe
        let firstProcess = runner.lastProcess(for: .ollama)

        let restart = Task { await supervisor.restart(.ollama) }
        await waitForProbeCalls(probe, toReach: 2) // the restart's start parked too
        let restartedProcess = runner.lastProcess(for: .ollama)

        await probe.release(false) // the stale first start fails its readiness
        await probe.release(true) // the restart's start passes
        _ = await firstStart.value
        _ = await restart.value

        let state = await supervisor.state(of: .ollama)
        XCTAssertEqual(state, .running)
        XCTAssertNotIdentical(firstProcess, restartedProcess)
        XCTAssertEqual(
            restartedProcess?.terminateCount, 0,
            "the live process must not be orphaned by the stale start"
        )
    }

    func testOperatorStopDuringAHealthProbeIsNotUndoneByARestart() async throws {
        // Reentrancy hazard: an operator stops a service while a health tick is parked
        // on that service's probe. When the probe resumes and reports unhealthy, the
        // tick must not resurrect the service the operator just stopped.
        let runner = FakeServiceRunner()
        let probe = ParkingHealthProbe()
        let ollama = try ServiceSpec(
            service: .ollama,
            executable: "ollama",
            readiness: .http(XCTUnwrap(URL(string: "http://127.0.0.1:11434/api/version")))
        )
        let supervisor = makeSupervisor(
            runner: runner, probe: probe, readinessAttempts: 1, specs: [ollama]
        )

        // Bring the service up: its readiness probe parks, then passes.
        let startTask = Task { await supervisor.start(.ollama) }
        await waitForProbeCalls(probe, toReach: 1)
        await probe.release(true)
        _ = await startTask.value
        let runningState = await supervisor.state(of: .ollama)
        XCTAssertEqual(runningState, .running)

        // A monitor tick parks on the health probe; the operator stops the service
        // during that await, then the probe resolves unhealthy.
        let tick = Task { await supervisor.checkHealth() }
        await waitForProbeCalls(probe, toReach: 2)
        await supervisor.stop(.ollama)
        await probe.release(false)
        _ = await tick.value

        let state = await supervisor.state(of: .ollama)
        XCTAssertEqual(state, .stopped, "an operator stop must not be undone by the tick")
        XCTAssertEqual(runner.launchCount, 1, "the service must not be relaunched")
    }

    func testResolveExecutableRejectsPathAndUsesTrustedDirectories() throws {
        // A bare name is resolved only within the trusted directories, never PATH, and
        // an absolute path is honored verbatim. This is the PATH-hijacking backstop.
        let fileManager = FileManager.default
        let trusted = fileManager.temporaryDirectory
            .appendingPathComponent("sotto-trusted-\(UUID().uuidString)", isDirectory: true)
        let untrusted = fileManager.temporaryDirectory
            .appendingPathComponent("sotto-untrusted-\(UUID().uuidString)", isDirectory: true)
        try fileManager.createDirectory(at: trusted, withIntermediateDirectories: true)
        try fileManager.createDirectory(at: untrusted, withIntermediateDirectories: true)
        defer {
            try? fileManager.removeItem(at: trusted)
            try? fileManager.removeItem(at: untrusted)
        }

        // A trojan of the same name sits in an untrusted directory; the real one is in
        // the trusted directory.
        let trojan = untrusted.appendingPathComponent("sotto-sidecar")
        let real = trusted.appendingPathComponent("sotto-sidecar")
        let executable: [FileAttributeKey: Any] = [.posixPermissions: 0o755]
        XCTAssertTrue(fileManager.createFile(atPath: trojan.path, contents: Data(), attributes: executable))
        XCTAssertTrue(fileManager.createFile(atPath: real.path, contents: Data(), attributes: executable))

        // Resolution ignores the untrusted directory entirely and finds the trusted one.
        let resolved = try ProcessServiceRunner.resolveExecutable(
            "sotto-sidecar", trustedDirectories: [trusted]
        )
        XCTAssertEqual(resolved.path, real.path)

        // A name absent from the trusted directories is not resolved from anywhere else.
        XCTAssertThrowsError(
            try ProcessServiceRunner.resolveExecutable("ollama", trustedDirectories: [trusted])
        ) { error in
            XCTAssertEqual(error as? ServiceRunnerError, .executableNotFound("ollama"))
        }

        // An absolute path is used verbatim without a directory search.
        let absolute = try ProcessServiceRunner.resolveExecutable(
            trojan.path, trustedDirectories: [trusted]
        )
        XCTAssertEqual(absolute.path, trojan.path)
    }

    func testStartAllAndStopAllDriveEveryManagedService() async {
        let runner = FakeServiceRunner()
        let probe = StubHealthProbe(healthy: true)
        let supervisor = makeSupervisor(runner: runner, probe: probe)
        let managed = await supervisor.services

        await supervisor.startAll()
        for service in managed {
            let state = await supervisor.state(of: service)
            XCTAssertEqual(state, .running, "\(service) should be running")
        }
        XCTAssertEqual(runner.launchCount, managed.count)

        await supervisor.stopAll()
        for service in managed {
            let state = await supervisor.state(of: service)
            XCTAssertEqual(state, .stopped, "\(service) should be stopped")
        }
    }

    func testEveryManagedServiceCanBeDrivenWhenAllSpecsAreSupervised() async {
        // When an operator opts every service in (required plus optional speech), the
        // supervisor drives all of them.
        let runner = FakeServiceRunner()
        let probe = StubHealthProbe(healthy: true)
        let supervisor = makeSupervisor(runner: runner, probe: probe, specs: ServiceSpec.all)

        await supervisor.startAll()
        for service in ManagedService.allCases {
            let state = await supervisor.state(of: service)
            XCTAssertEqual(state, .running, "\(service) should be running")
        }
        XCTAssertEqual(runner.launchCount, ManagedService.allCases.count)
    }

    // MARK: - Helpers

    /// Spins until the probe has parked at least `count` calls, so the test can be sure
    /// both in-flight starts are suspended before it releases them.
    private func waitForProbeCalls(_ probe: ParkingHealthProbe, toReach count: Int) async {
        for _ in 0 ..< 10000 {
            if await probe.callCount() >= count {
                return
            }
            await Task.yield()
        }
        XCTFail("probe never reached \(count) parked calls")
    }

    private func makeSupervisor(
        runner: ServiceRunner,
        probe: HealthProbe,
        maxRestarts: Int = 3,
        readinessAttempts: Int = 5,
        specs: [ServiceSpec] = ServiceSpec.defaults
    ) -> Supervisor {
        Supervisor(
            specs: specs,
            runner: runner,
            probe: probe,
            maxRestarts: maxRestarts,
            readinessAttempts: readinessAttempts,
            readinessDelayNanoseconds: 0
        )
    }
}
