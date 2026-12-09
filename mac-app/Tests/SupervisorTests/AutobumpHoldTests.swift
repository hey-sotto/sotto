// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

@testable import Supervisor
import XCTest

/// The supervisor stands back from Ollama while an autobump lock is held, so it neither
/// restarts it nor rewrites its plist under the switcher or a measurement window.
final class AutobumpHoldTests: XCTestCase {
    private let clockNow = Date(timeIntervalSince1970: 1_800_000_000)
    private var directory: URL!

    override func setUpWithError() throws {
        directory = FileManager.default.temporaryDirectory
            .appendingPathComponent("autobump-hold-\(UUID().uuidString)")
        try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
    }

    override func tearDownWithError() throws {
        try? FileManager.default.removeItem(at: directory)
    }

    private func writeLock(
        _ name: String = "run.lock",
        pid: Int = 4242,
        deadlineOffset: TimeInterval = 3600,
        fractional: Bool = false,
        startTime: String = "1"
    ) throws {
        let formatter = ISO8601DateFormatter()
        if fractional {
            formatter.formatOptions = [.withInternetDateTime, .withFractionalSeconds]
        }
        let deadline = formatter.string(from: clockNow.addingTimeInterval(deadlineOffset))
        let body = #"{"pid": \#(pid), "start_time": "\#(startTime)", "phase": "window", "deadline": "\#(deadline)"}"#
        try body.write(to: directory.appendingPathComponent(name), atomically: true, encoding: .utf8)
    }

    private final class LogBox: @unchecked Sendable {
        private let queue = DispatchQueue(label: "log")
        private var lines: [String] = []
        func add(_ line: String) {
            queue.sync { lines.append(line) }
        }

        var all: [String] {
            queue.sync { lines }
        }
    }

    private func makeSupervisor(
        runner: FakeServiceRunner,
        alivePids: Set<Int32> = [4242],
        actualStartTime: String? = "1",
        specs: [ServiceSpec]? = nil,
        log: LogBox = LogBox()
    ) -> Supervisor {
        let instant = clockNow
        let lock = AutobumpLock(
            stateDirectory: directory,
            now: { instant },
            isProcessAlive: { alivePids.contains($0) },
            processStartTime: { _ in actualStartTime },
            log: { log.add($0) }
        )
        return Supervisor(
            specs: specs ?? [
                ServiceSpec(service: .ollama, executable: "ollama"),
                ServiceSpec(service: .orchestrator, executable: "orch"),
            ],
            runner: runner,
            probe: StubHealthProbe(healthy: true),
            readinessAttempts: 1,
            readinessDelayNanoseconds: 0,
            autobumpLock: lock
        )
    }

    func testAHeldLockSkipsTheRestartAndSpendsNoBudget() async throws {
        let runner = FakeServiceRunner()
        let supervisor = makeSupervisor(runner: runner)
        await supervisor.start(.ollama)
        try writeLock()
        runner.lastProcess(for: .ollama)?.simulateCrash()

        await supervisor.checkHealth()

        let state = await supervisor.state(of: .ollama)
        let restarts = await supervisor.restartCount(of: .ollama)
        XCTAssertEqual(state, .heldByAutobump)
        XCTAssertEqual(restarts, 0)
        XCTAssertEqual(runner.launchCount, 1)
        XCTAssertEqual(runner.lastProcess(for: .ollama)?.terminateCount, 0)
    }

    func testTheSwitchLockHoldsToo() async throws {
        let runner = FakeServiceRunner()
        let supervisor = makeSupervisor(runner: runner)
        await supervisor.start(.ollama)
        try writeLock("switch.lock", fractional: true)
        runner.lastProcess(for: .ollama)?.simulateCrash()

        await supervisor.checkHealth()

        let state = await supervisor.state(of: .ollama)
        XCTAssertEqual(state, .heldByAutobump)
        XCTAssertEqual(runner.launchCount, 1)
    }

    func testAnOperatorStartWhileHeldLaunchesNothing() async throws {
        let runner = FakeServiceRunner()
        let supervisor = makeSupervisor(runner: runner)
        try writeLock()

        await supervisor.start(.ollama)

        let state = await supervisor.state(of: .ollama)
        XCTAssertEqual(state, .heldByAutobump)
        XCTAssertEqual(runner.launchCount, 0)
    }

    func testOtherServicesAreUnaffectedByTheLock() async throws {
        let runner = FakeServiceRunner()
        let supervisor = makeSupervisor(runner: runner)
        await supervisor.start(.orchestrator)
        try writeLock()
        runner.lastProcess(for: .orchestrator)?.simulateCrash()

        await supervisor.checkHealth()

        let restarts = await supervisor.restartCount(of: .orchestrator)
        XCTAssertEqual(restarts, 1)
        XCTAssertEqual(runner.launched.filter { $0 == .orchestrator }.count, 2)
    }

    func testTheNormalPathResumesOnceTheLockIsGone() async throws {
        let runner = FakeServiceRunner()
        let supervisor = makeSupervisor(runner: runner)
        await supervisor.start(.ollama)
        try writeLock()
        runner.lastProcess(for: .ollama)?.simulateCrash()
        await supervisor.checkHealth()

        try FileManager.default.removeItem(at: directory.appendingPathComponent("run.lock"))
        await supervisor.checkHealth()

        let state = await supervisor.state(of: .ollama)
        XCTAssertEqual(state, .running)
        XCTAssertEqual(runner.launchCount, 2)
    }

    func testADeadOwnerIsStaleAndTheServiceRestarts() async throws {
        let runner = FakeServiceRunner()
        let supervisor = makeSupervisor(runner: runner, alivePids: [])
        await supervisor.start(.ollama)
        try writeLock()
        runner.lastProcess(for: .ollama)?.simulateCrash()

        await supervisor.checkHealth()

        XCTAssertEqual(runner.launchCount, 2)
    }

    func testAPastDeadlineIsStaleEvenWithALiveOwner() async throws {
        let runner = FakeServiceRunner()
        let supervisor = makeSupervisor(runner: runner)
        await supervisor.start(.ollama)
        try writeLock(deadlineOffset: -1)
        runner.lastProcess(for: .ollama)?.simulateCrash()

        await supervisor.checkHealth()

        XCTAssertEqual(runner.launchCount, 2)
    }

    func testNoLockRestartsNormally() async {
        let runner = FakeServiceRunner()
        let supervisor = makeSupervisor(runner: runner)
        await supervisor.start(.ollama)
        runner.lastProcess(for: .ollama)?.simulateCrash()

        await supervisor.checkHealth()

        XCTAssertEqual(runner.launchCount, 2)
    }

    func testAMalformedLockRestartsAndLogs() async throws {
        let runner = FakeServiceRunner()
        let log = LogBox()
        let supervisor = makeSupervisor(runner: runner, log: log)
        await supervisor.start(.ollama)
        try "not json".write(
            to: directory.appendingPathComponent("run.lock"), atomically: true, encoding: .utf8
        )
        runner.lastProcess(for: .ollama)?.simulateCrash()

        await supervisor.checkHealth()

        XCTAssertEqual(runner.launchCount, 2)
        XCTAssertTrue(log.all.contains { $0.contains("run.lock") })
    }

    func testStopWhileHeldBootsNothingOut() async throws {
        let runner = FakeServiceRunner()
        let supervisor = makeSupervisor(runner: runner)
        await supervisor.start(.ollama)
        try writeLock()

        await supervisor.stop(.ollama)

        let state = await supervisor.state(of: .ollama)
        XCTAssertEqual(state, .heldByAutobump)
        XCTAssertEqual(runner.lastProcess(for: .ollama)?.terminateCount, 0)
    }

    func testRestartWhileHeldTouchesNothing() async throws {
        let runner = FakeServiceRunner()
        let supervisor = makeSupervisor(runner: runner)
        await supervisor.start(.ollama)
        try writeLock()

        await supervisor.restart(.ollama)

        let state = await supervisor.state(of: .ollama)
        XCTAssertEqual(state, .heldByAutobump)
        XCTAssertEqual(runner.lastProcess(for: .ollama)?.terminateCount, 0)
        XCTAssertEqual(runner.launchCount, 1)
    }

    func testAFarFutureDeadlineIsNotTrusted() async throws {
        let runner = FakeServiceRunner()
        let supervisor = makeSupervisor(runner: runner)
        await supervisor.start(.ollama)
        try writeLock(deadlineOffset: AutobumpLock.maxTrustedDeadline + 60)
        runner.lastProcess(for: .ollama)?.simulateCrash()

        await supervisor.checkHealth()

        XCTAssertEqual(runner.launchCount, 2)
    }

    func testARecycledPidReadsAsStale() async throws {
        let runner = FakeServiceRunner()
        let supervisor = makeSupervisor(runner: runner, actualStartTime: "999")
        await supervisor.start(.ollama)
        try writeLock(startTime: "1")
        runner.lastProcess(for: .ollama)?.simulateCrash()

        await supervisor.checkHealth()

        XCTAssertEqual(runner.launchCount, 2)
    }

    func testAMatchingStartTimeHolds() async throws {
        let runner = FakeServiceRunner()
        let supervisor = makeSupervisor(runner: runner, actualStartTime: "1700000000")
        await supervisor.start(.ollama)
        try writeLock(startTime: "1700000000")
        runner.lastProcess(for: .ollama)?.simulateCrash()

        await supervisor.checkHealth()

        let state = await supervisor.state(of: .ollama)
        XCTAssertEqual(state, .heldByAutobump)
        XCTAssertEqual(runner.launchCount, 1)
    }

    func testAnUnknownStartTimeIsNeverAMismatch() async throws {
        let runner = FakeServiceRunner()
        let supervisor = makeSupervisor(runner: runner, actualStartTime: nil)
        await supervisor.start(.ollama)
        try writeLock(startTime: "1")
        runner.lastProcess(for: .ollama)?.simulateCrash()

        await supervisor.checkHealth()

        let state = await supervisor.state(of: .ollama)
        XCTAssertEqual(state, .heldByAutobump)
    }

    func testANonNumericStartTimeIsUnknownAndHolds() async throws {
        let runner = FakeServiceRunner()
        let supervisor = makeSupervisor(runner: runner, actualStartTime: "1700000000")
        await supervisor.start(.ollama)
        try writeLock(startTime: "Mon Dec 9 07:50:03 2026")
        runner.lastProcess(for: .ollama)?.simulateCrash()

        await supervisor.checkHealth()

        let state = await supervisor.state(of: .ollama)
        XCTAssertEqual(state, .heldByAutobump)
        XCTAssertEqual(runner.launchCount, 1)
    }

    func testAStartDuringTheHoldAdoptsARunningOllamaOnRelease() async throws {
        let runner = FakeServiceRunner()
        let supervisor = makeSupervisor(runner: runner, specs: ServiceSpec.defaults)
        try writeLock()
        await supervisor.start(.ollama)
        let held = await supervisor.state(of: .ollama)
        XCTAssertEqual(held, .heldByAutobump)

        try FileManager.default.removeItem(at: directory.appendingPathComponent("run.lock"))
        await supervisor.checkHealth()

        let state = await supervisor.state(of: .ollama)
        let external = await supervisor.isExternal(of: .ollama)
        XCTAssertEqual(state, .running)
        XCTAssertTrue(external, "the healthy Ollama autobump left running is adopted")
        XCTAssertEqual(runner.launchCount, 0)
    }
}

/// The lock reader's own helpers, with no supervisor involved.
final class AutobumpLockHelperTests: XCTestCase {
    func testTheKernelReportsThisProcessStartTime() {
        let start = AutobumpLock.kernelStartTime(getpid())
        XCTAssertNotNil(start.flatMap { Int($0) })
    }

    func testTheDefaultDirectoryFollowsTheXDGStateHome() {
        let home = URL(fileURLWithPath: "/home/x")
        XCTAssertEqual(
            AutobumpLock.defaultStateDirectory(environment: ["XDG_STATE_HOME": "/s"], home: home).path,
            "/s/sotto-autobump"
        )
        XCTAssertEqual(
            AutobumpLock.defaultStateDirectory(environment: [:], home: home).path,
            "/home/x/.local/state/sotto-autobump"
        )
    }
}
