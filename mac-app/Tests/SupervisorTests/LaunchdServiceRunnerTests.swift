// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

@testable import Supervisor
import TransportClient
import XCTest

/// A stateful stand-in for launchd. A `bootout` leaves the agent's pid visible for
/// `dyingPolls` further `pid(label:)` reads (a graceful shutdown), and a `bootstrap` while a pid
/// is still visible fails the way the real one does (exit 5, "Input/output error"). Once the
/// pid is gone a `bootstrap` loads the agent and it runs as `nextPid`.
final class FakeLaunchctl: LaunchctlControl, @unchecked Sendable {
    private(set) var bootstrapped: [(plistPath: String, label: String)] = []
    private(set) var bootedOut: [String] = []
    private(set) var failedBootstraps = 0
    /// The pid launchd reports now. Set before a launch to model a running agent.
    var runningPid: Int32?
    /// How many `pid(label:)` reads still show the old pid after a `bootout`.
    var dyingPolls = 0
    /// The pid a successful `bootstrap` starts the agent as.
    var nextPid: Int32 = 4242
    /// Whether a booted-out agent ever exits. False models a service that ignores SIGTERM.
    var exitsAfterBootout = true

    /// After a `bootstrap`, `pid(label:)` reads nil this many times before the agent shows a pid,
    /// modelling launchd's on-demand-only login domain (`pending spawn`): loaded, no pid yet.
    var spawnDelayPolls = 0
    /// How many `bootstrap` calls still fail with exit 5 before one succeeds.
    var failBootstrapsBeforeSuccess = 0
    private(set) var loaded = false

    private var remainingPolls: Int?
    private var spawnRemaining: Int?

    func isLoaded(label _: String) -> Bool {
        loaded || runningPid != nil
    }

    func bootstrap(plistPath: String, label: String) throws {
        if failBootstrapsBeforeSuccess > 0 {
            failBootstrapsBeforeSuccess -= 1
            failedBootstraps += 1
            throw LaunchdRunnerError.bootstrapFailed("Bootstrap failed: 5: Input/output error")
        }
        if runningPid != nil {
            failedBootstraps += 1
            throw LaunchdRunnerError.bootstrapFailed("Bootstrap failed: 5: Input/output error")
        }
        bootstrapped.append((plistPath, label))
        loaded = true
        if spawnDelayPolls > 0 {
            spawnRemaining = spawnDelayPolls
        } else {
            runningPid = nextPid
        }
    }

    func bootout(label: String) {
        bootedOut.append(label)
        if runningPid == nil {
            loaded = false
            spawnRemaining = nil
        }
        guard runningPid != nil, exitsAfterBootout else { return }
        if dyingPolls == 0 {
            runningPid = nil
        } else {
            remainingPolls = dyingPolls
        }
    }

    func pid(label _: String) -> Int32? {
        if let spawn = spawnRemaining {
            if spawn <= 0 {
                runningPid = nextPid
                spawnRemaining = nil
            } else {
                spawnRemaining = spawn - 1
            }
        }
        if let remaining = remainingPolls, runningPid != nil {
            if remaining <= 0 {
                runningPid = nil
                loaded = false
                remainingPolls = nil
            } else {
                remainingPolls = remaining - 1
            }
        }
        return runningPid
    }
}

/// Records the launchctl argument lists a `SystemLaunchctl` was driven with.
final class CallLog: @unchecked Sendable {
    private let lock = NSLock()
    private var calls: [[String]] = []

    func add(_ arguments: [String]) {
        lock.withLock { calls.append(arguments) }
    }

    var all: [[String]] {
        lock.withLock { calls }
    }
}

/// Records the delays a runner asked for instead of sleeping.
final class RecordedSleeps: @unchecked Sendable {
    private(set) var delays: [TimeInterval] = []

    func record(_ delay: TimeInterval) {
        delays.append(delay)
    }
}

/// A launchctl whose bootstrap always refuses and whose agent is never loaded.
struct RefusingLaunchctl: LaunchctlControl {
    func bootstrap(plistPath _: String, label _: String) throws {
        throw LaunchdRunnerError.bootstrapFailed("Bootstrap failed: 5: Input/output error")
    }

    func bootout(label _: String) {}
    func pid(label _: String) -> Int32? {
        nil
    }

    func isLoaded(label _: String) -> Bool {
        false
    }
}

/// Tests for the launchd-backed service runner: the "app manages launchd" posture where
/// each service is a durable LaunchAgent the app installs and controls, not a child
/// process it parents.
final class LaunchdServiceRunnerTests: XCTestCase {
    func testLabelIsTheDoyledItReverseDomain() {
        XCTAssertEqual(LaunchdServiceRunner.label(for: .orchestrator), "com.doyled-it.sotto.orchestrator")
        XCTAssertEqual(LaunchdServiceRunner.label(for: .sidecar), "com.doyled-it.sotto.sidecar")
        XCTAssertEqual(LaunchdServiceRunner.label(for: .ollama), "com.doyled-it.sotto.ollama")
    }

    func testRenderedPlistCarriesTheDurablePostureAndEnvironment() throws {
        let data = try LaunchdServiceRunner.renderPlist(
            label: "com.doyled-it.sotto.orchestrator",
            executablePath: "/opt/sotto/sotto-orchestrator",
            arguments: ["--flag"],
            environment: ["OLLAMA_HOST": "http://localhost:3000/api/proxy", "PATH": "/opt/homebrew/bin"],
            logPaths: (out: "/logs/out.log", err: "/logs/err.log")
        )
        let plist = try XCTUnwrap(try PropertyListSerialization.propertyList(from: data, format: nil) as? [String: Any])
        XCTAssertEqual(plist["Label"] as? String, "com.doyled-it.sotto.orchestrator")
        XCTAssertEqual(plist["ProgramArguments"] as? [String], ["/opt/sotto/sotto-orchestrator", "--flag"])
        XCTAssertEqual(plist["RunAtLoad"] as? Bool, true)
        XCTAssertEqual(plist["KeepAlive"] as? Bool, true)
        XCTAssertEqual(plist["StandardOutPath"] as? String, "/logs/out.log")
        let env = plist["EnvironmentVariables"] as? [String: String]
        XCTAssertEqual(env?["OLLAMA_HOST"], "http://localhost:3000/api/proxy")
    }

    func testLaunchWritesThePlistAndReloadsTheAgent() async throws {
        let tmp = URL(fileURLWithPath: NSTemporaryDirectory()).appendingPathComponent(UUID().uuidString)
        let agents = tmp.appendingPathComponent("LaunchAgents")
        let logs = tmp.appendingPathComponent("Logs")
        defer { try? FileManager.default.removeItem(at: tmp) }

        let fake = FakeLaunchctl()
        let runner = LaunchdServiceRunner(
            trustedDirectories: [],
            launchAgentsDirectory: agents,
            logDirectory: logs,
            control: fake
        )
        // An absolute executable path resolves verbatim, so no trusted dir is needed.
        let spec = ServiceSpec(service: .sidecar, executable: "/usr/bin/true", arguments: ["listen"])

        let handle = try await runner.launch(spec)

        let plistURL = agents.appendingPathComponent("com.doyled-it.sotto.sidecar.plist")
        XCTAssertTrue(FileManager.default.fileExists(atPath: plistURL.path), "plist was not written")
        // Reload is boot-out-then-bootstrap so a stale copy cannot linger.
        XCTAssertEqual(fake.bootedOut, ["com.doyled-it.sotto.sidecar"])
        XCTAssertEqual(fake.bootstrapped.map(\.label), ["com.doyled-it.sotto.sidecar"])
        // The handle reflects launchd's reported pid.
        XCTAssertTrue(handle.isRunning)
        XCTAssertEqual(handle.processIdentifier, 4242)
    }

    func testRelaunchWaitsForARunningAgentToExitBeforeBootstrapping() async throws {
        for service in [ManagedService.recognizer, .orchestrator, .sidecar] {
            let tmp = URL(fileURLWithPath: NSTemporaryDirectory()).appendingPathComponent(UUID().uuidString)
            defer { try? FileManager.default.removeItem(at: tmp) }
            let fake = FakeLaunchctl()
            fake.runningPid = 777 // survived an app quit
            fake.dyingPolls = 3 // uvicorn's graceful shutdown outlasts the bootout call
            let sleeps = RecordedSleeps()
            let runner = LaunchdServiceRunner(
                trustedDirectories: [],
                launchAgentsDirectory: tmp.appendingPathComponent("LaunchAgents"),
                logDirectory: tmp.appendingPathComponent("Logs"),
                control: fake,
                sleep: sleeps.record
            )

            let spec = ServiceSpec(service: service, executable: "/usr/bin/true", arguments: [])
            let handle = try await runner.launch(spec)

            XCTAssertEqual(fake.failedBootstraps, 0, "\(service): bootstrapped while the old process was still exiting")
            XCTAssertEqual(fake.bootstrapped.count, 1)
            XCTAssertEqual(sleeps.delays.count, 3, "\(service): should have polled until the old pid cleared")
            XCTAssertEqual(handle.processIdentifier, 4242, "\(service): handle must be the new process")
        }
    }

    func testLaunchFailsWhenTheOldAgentNeverExits() async throws {
        let tmp = URL(fileURLWithPath: NSTemporaryDirectory()).appendingPathComponent(UUID().uuidString)
        defer { try? FileManager.default.removeItem(at: tmp) }
        let fake = FakeLaunchctl()
        fake.runningPid = 777
        fake.exitsAfterBootout = false
        let sleeps = RecordedSleeps()
        let runner = LaunchdServiceRunner(
            trustedDirectories: [],
            launchAgentsDirectory: tmp.appendingPathComponent("LaunchAgents"),
            logDirectory: tmp.appendingPathComponent("Logs"),
            control: fake,
            sleep: sleeps.record
        )

        do {
            _ = try await runner.launch(ServiceSpec(service: .recognizer, executable: "/usr/bin/true", arguments: []))
            XCTFail("expected the launch to throw")
        } catch {
            XCTAssertEqual(
                error as? LaunchdRunnerError,
                .previousInstanceDidNotExit(label: "com.doyled-it.sotto.recognizer")
            )
        }
        XCTAssertTrue(fake.bootstrapped.isEmpty, "must not bootstrap over a live process")
        XCTAssertFalse(sleeps.delays.isEmpty)
    }

    func testLaunchSurfacesABootstrapFailureInsteadOfReportingTheOldPid() async throws {
        // The agent exited, but launchd still refuses the plist: the failure must reach the caller.
        let tmp = URL(fileURLWithPath: NSTemporaryDirectory()).appendingPathComponent(UUID().uuidString)
        defer { try? FileManager.default.removeItem(at: tmp) }
        let runner = LaunchdServiceRunner(
            trustedDirectories: [],
            launchAgentsDirectory: tmp.appendingPathComponent("LaunchAgents"),
            logDirectory: tmp.appendingPathComponent("Logs"),
            control: RefusingLaunchctl(),
            sleep: { _ in }
        )
        do {
            _ = try await runner.launch(ServiceSpec(service: .recognizer, executable: "/usr/bin/true", arguments: []))
            XCTFail("expected the launch to throw")
        } catch {
            XCTAssertEqual(error as? LaunchdRunnerError, .bootstrapFailed("Bootstrap failed: 5: Input/output error"))
        }
    }

    func testSystemBootstrapThrowsOnExit5EvenWhenAPidIsStillVisible() {
        // Real launchctl: exit 5 "Input/output error" for a load over an exiting agent, and for a
        // duplicate load. `print` still shows the old pid, which must not turn the failure into success.
        let calls = CallLog()
        let control = SystemLaunchctl { arguments in
            calls.add(arguments)
            if arguments.first == "print" {
                return LaunchctlResult(status: 0, stdout: "\tpid = 4242\n", stderr: "")
            }
            return LaunchctlResult(status: 5, stdout: "", stderr: "Bootstrap failed: 5: Input/output error")
        }
        XCTAssertThrowsError(try control.bootstrap(plistPath: "/x.plist", label: "com.doyled-it.sotto.recognizer")) {
            XCTAssertEqual($0 as? LaunchdRunnerError, .bootstrapFailed("Bootstrap failed: 5: Input/output error"))
        }
        XCTAssertFalse(calls.all.contains { $0.first == "enable" }, "a failed bootstrap must not go on to enable")
    }

    func testSystemBootstrapSucceedsAndEnablesTheLabel() throws {
        let calls = CallLog()
        let control = SystemLaunchctl { arguments in
            calls.add(arguments)
            return LaunchctlResult(status: 0, stdout: "", stderr: "")
        }
        try control.bootstrap(plistPath: "/x.plist", label: "com.doyled-it.sotto.recognizer")
        XCTAssertEqual(calls.all.map(\.first), ["bootstrap", "enable"])
    }

    func testStoppedAgentReportsNotRunningAndTerminateBootsOut() {
        let fake = FakeLaunchctl()
        fake.runningPid = nil
        let handle = LaunchdRunningService(label: "com.doyled-it.sotto.orchestrator", control: fake)
        XCTAssertFalse(handle.isRunning)
        XCTAssertEqual(handle.processIdentifier, -1)
        handle.terminate()
        XCTAssertEqual(fake.bootedOut, ["com.doyled-it.sotto.orchestrator"])
    }

    // MARK: - Adoption, cold boot, bootstrap retry

    private struct Rig {
        let tmp: URL
        let agents: URL
        let fake: FakeLaunchctl
        let sleeps: RecordedSleeps
        let runner: LaunchdServiceRunner
        var plistURL: URL {
            agents.appendingPathComponent("com.doyled-it.sotto.sidecar.plist")
        }
    }

    private func makeRig(
        buildIdentity: String? = nil, fake: FakeLaunchctl = FakeLaunchctl(), agentsName: String = "LaunchAgents"
    ) -> Rig {
        let tmp = URL(fileURLWithPath: NSTemporaryDirectory()).appendingPathComponent(UUID().uuidString)
        let agents = tmp.appendingPathComponent(agentsName)
        let sleeps = RecordedSleeps()
        let runner = LaunchdServiceRunner(
            trustedDirectories: [],
            launchAgentsDirectory: agents,
            logDirectory: tmp.appendingPathComponent("Logs"),
            control: fake,
            sleep: sleeps.record,
            buildIdentity: buildIdentity
        )
        addTeardownBlock { try? FileManager.default.removeItem(at: tmp) }
        return Rig(tmp: tmp, agents: agents, fake: fake, sleeps: sleeps, runner: runner)
    }

    private func sidecarSpec(
        executable: String = "/usr/bin/true", environment: [String: String] = [:]
    ) -> ServiceSpec {
        ServiceSpec(service: .sidecar, executable: executable, arguments: ["listen"], environment: environment)
    }

    private func modificationDate(_ url: URL) throws -> Date {
        try XCTUnwrap(FileManager.default.attributesOfItem(atPath: url.path)[.modificationDate] as? Date)
    }

    func testAdoptTakesOverARunningAgentWhoseRenderedPlistMatchesWithoutWriting() async throws {
        let rig = makeRig()
        let spec = sidecarSpec()
        _ = try await rig.runner.launch(spec)
        // Pin the plist's mtime in the past: a rewrite by adopt would move it to now.
        let pinned = Date(timeIntervalSince1970: 1_700_000_000)
        try FileManager.default.setAttributes([.modificationDate: pinned], ofItemAtPath: rig.plistURL.path)
        let before = try modificationDate(rig.plistURL)
        XCTAssertEqual(before, pinned)
        let bootouts = rig.fake.bootedOut.count
        let bootstraps = rig.fake.bootstrapped.count

        let handle = await rig.runner.adopt(spec)

        let adopted = try XCTUnwrap(handle)
        XCTAssertEqual(adopted.processIdentifier, 4242)
        XCTAssertTrue(adopted.isDurable)
        XCTAssertEqual(rig.fake.bootedOut.count, bootouts)
        XCTAssertEqual(rig.fake.bootstrapped.count, bootstraps)
        XCTAssertEqual(try modificationDate(rig.plistURL), before)
    }

    func testAdoptWritesNothingWhenThereIsNoPlist() async {
        let rig = makeRig()
        rig.fake.runningPid = 99
        let handle = await rig.runner.adopt(sidecarSpec())
        XCTAssertNil(handle)
        XCTAssertFalse(FileManager.default.fileExists(atPath: rig.agents.path), "adopt must create no directory")
    }

    func testAdoptRefusesADifferingPlist() async throws {
        let rig = makeRig()
        _ = try await rig.runner.launch(sidecarSpec(environment: ["A": "1"]))
        let handle = await rig.runner.adopt(sidecarSpec(environment: ["A": "2"]))
        XCTAssertNil(handle)
    }

    func testAdoptRefusesALoadedAgentWithNoPid() async throws {
        let rig = makeRig(fake: FakeLaunchctl())
        let spec = sidecarSpec()
        _ = try await rig.runner.launch(spec)
        rig.fake.runningPid = nil
        let handle = await rig.runner.adopt(spec)
        XCTAssertNil(handle)
    }

    func testAdoptRefusesAnUnresolvableExecutable() async {
        let rig = makeRig()
        rig.fake.runningPid = 99
        let spec = ServiceSpec(service: .sidecar, executable: "no-such-binary")
        let handle = await rig.runner.adopt(spec)
        XCTAssertNil(handle)
    }

    func testAdoptRefusesAnExecutableTouchedAfterThePlistWasWritten() async throws {
        let rig = makeRig()
        let binary = rig.tmp.appendingPathComponent("sotto-sidecar")
        try FileManager.default.createDirectory(at: rig.tmp, withIntermediateDirectories: true)
        try Data("#!/bin/sh\n".utf8).write(to: binary)
        try FileManager.default.setAttributes([.modificationDate: Date(timeIntervalSince1970: 1_700_000_000)],
                                              ofItemAtPath: binary.path)
        let spec = sidecarSpec(executable: binary.path)
        _ = try await rig.runner.launch(spec)
        let sameBinary = await rig.runner.adopt(spec)
        XCTAssertNotNil(sameBinary)

        try FileManager.default.setAttributes([.modificationDate: Date(timeIntervalSince1970: 1_800_000_000)],
                                              ofItemAtPath: binary.path)
        let updated = await rig.runner.adopt(spec)
        XCTAssertNil(updated, "an updated binary at the same path must restart, not be adopted")
    }

    func testAdoptRefusesADifferentBuildIdentity() async throws {
        let old = makeRig(buildIdentity: "1.0|1")
        let spec = sidecarSpec()
        _ = try await old.runner.launch(spec)
        let newer = LaunchdServiceRunner(
            trustedDirectories: [],
            launchAgentsDirectory: old.agents,
            logDirectory: old.tmp.appendingPathComponent("Logs"),
            control: old.fake,
            sleep: { _ in },
            buildIdentity: "1.1|2"
        )
        let handle = await newer.adopt(spec)
        XCTAssertNil(handle)
        let same = await old.runner.adopt(spec)
        XCTAssertNotNil(same)
    }

    func testAdoptComparesThePlistSemanticallyNotByBytes() async throws {
        let rig = makeRig()
        let spec = sidecarSpec(environment: ["A": "1", "B": "2"])
        _ = try await rig.runner.launch(spec)
        let data = try Data(contentsOf: rig.plistURL)
        let parsed = try PropertyListSerialization.propertyList(from: data, format: nil)
        let binary = try PropertyListSerialization.data(fromPropertyList: parsed, format: .binary, options: 0)
        try binary.write(to: rig.plistURL)
        let handle = await rig.runner.adopt(spec)
        XCTAssertNotNil(handle)
    }

    func testBootstrapIsRetriedAfterExit5() async throws {
        let fake = FakeLaunchctl()
        fake.failBootstrapsBeforeSuccess = 2
        let rig = makeRig(fake: fake)
        let handle = try await rig.runner.launch(sidecarSpec())
        XCTAssertEqual(handle.processIdentifier, 4242)
        XCTAssertEqual(fake.failedBootstraps, 2)
        XCTAssertEqual(fake.bootstrapped.count, 1)
        XCTAssertEqual(fake.bootedOut.count, 3, "the first bootout plus one before each retry")
        XCTAssertEqual(rig.sleeps.delays, [LaunchdServiceRunner.bootstrapRetryInterval,
                                           LaunchdServiceRunner.bootstrapRetryInterval])
    }

    func testBootstrapGivesUpAfterTheLastAttemptAndThrowsTheLastError() async {
        let fake = FakeLaunchctl()
        fake.failBootstrapsBeforeSuccess = 100
        let rig = makeRig(fake: fake)
        do {
            _ = try await rig.runner.launch(sidecarSpec())
            XCTFail("expected a throw")
        } catch {
            XCTAssertEqual(error as? LaunchdRunnerError, .bootstrapFailed("Bootstrap failed: 5: Input/output error"))
        }
        XCTAssertEqual(fake.failedBootstraps, LaunchdServiceRunner.bootstrapAttempts)
    }

    func testLaunchOverAPendingSpawnReportsLoadedButNotRunningUntilThePollsElapse() async throws {
        let fake = FakeLaunchctl()
        fake.spawnDelayPolls = 2
        let rig = makeRig(fake: fake)
        let handle = try await rig.runner.launch(sidecarSpec())
        XCTAssertTrue(handle.isLoaded)
        XCTAssertFalse(handle.isRunning)
        XCTAssertFalse(handle.isRunning)
        XCTAssertTrue(handle.isRunning)
    }

    func testSystemIsLoadedFollowsPrintExitStatus() {
        let loaded = SystemLaunchctl { _ in LaunchctlResult(status: 0, stdout: "", stderr: "") }
        let missing = SystemLaunchctl { _ in LaunchctlResult(status: 113, stdout: "", stderr: "") }
        XCTAssertTrue(loaded.isLoaded(label: "x"))
        XCTAssertFalse(missing.isLoaded(label: "x"))
    }

    func testOrchestratorRoutesThroughTheProxyOverrideWithKey() {
        let configuration = ServiceConfiguration(
            ollamaHostOverride: "http://localhost:3000/api/proxy",
            ollamaApiKey: "oa-secret"
        )
        let spec = ServiceSpec.default(for: .orchestrator, configuration: configuration)
        XCTAssertEqual(spec.environment["OLLAMA_HOST"], "http://localhost:3000/api/proxy")
        XCTAssertEqual(spec.environment["SOTTO_OLLAMA_API_KEY"], "oa-secret")
    }

    func testOrchestratorDefaultsToDirectOllamaWithNoKey() {
        let spec = ServiceSpec.default(for: .orchestrator, configuration: .defaults)
        XCTAssertEqual(spec.environment["OLLAMA_HOST"], "http://127.0.0.1:11434")
        XCTAssertNil(spec.environment["SOTTO_OLLAMA_API_KEY"])
    }

    func testConfigurationDecodesOlderFormMissingTheProxyKeys() throws {
        // A config persisted before the proxy fields existed must still load, defaulting
        // the new keys to unset rather than failing and resetting every other knob.
        let legacy = #"{"orchestratorPort":8000,"ollamaPort":11434,"irohBindPort":0,"#
            + #""relayURL":"","fastModel":"","qualityModel":""}"#
        let configuration = try JSONDecoder().decode(ServiceConfiguration.self, from: Data(legacy.utf8))
        XCTAssertEqual(configuration.ollamaHostOverride, "")
        XCTAssertEqual(configuration.ollamaApiKey, "")
        XCTAssertEqual(configuration.orchestratorPort, 8000)
    }
}

extension LaunchdServiceRunnerTests {
    func testAdoptRefusesAnOnedirWhoseInternalFolderWasRebuilt() async throws {
        // A PyInstaller onedir keeps its payload in `_internal` beside a small launcher: a rebuild
        // that leaves the launcher's mtime and size alone must still read as a different plist.
        let rig = makeRig()
        let folder = rig.tmp.appendingPathComponent("onedir")
        let internalDirectory = folder.appendingPathComponent("_internal")
        try FileManager.default.createDirectory(at: internalDirectory, withIntermediateDirectories: true)
        let binary = folder.appendingPathComponent("launcher")
        let payload = internalDirectory.appendingPathComponent("base_library.zip")
        for url in [binary, payload] {
            try Data("one".utf8).write(to: url)
            try FileManager.default.setAttributes(
                [.modificationDate: Date(timeIntervalSince1970: 1_700_000_000)], ofItemAtPath: url.path
            )
        }
        let spec = sidecarSpec(executable: binary.path)
        _ = try await rig.runner.launch(spec)
        let same = await rig.runner.adopt(spec)
        XCTAssertNotNil(same)

        try FileManager.default.setAttributes(
            [.modificationDate: Date(timeIntervalSince1970: 1_800_000_000)], ofItemAtPath: payload.path
        )
        let rebuilt = await rig.runner.adopt(spec)
        XCTAssertNil(rebuilt, "a rebuilt `_internal` behind an unchanged launcher must restart, not be adopted")
    }
}
