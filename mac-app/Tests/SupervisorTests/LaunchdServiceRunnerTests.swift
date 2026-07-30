// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

@testable import Supervisor
import TransportClient
import XCTest

/// Records launchctl calls and returns a canned pid, so the launchd runner is tested
/// without touching the real service-management database.
final class FakeLaunchctl: LaunchctlControl, @unchecked Sendable {
    private(set) var bootstrapped: [(plistPath: String, label: String)] = []
    private(set) var bootedOut: [String] = []
    var runningPid: Int32?

    func bootstrap(plistPath: String, label: String) throws {
        bootstrapped.append((plistPath, label))
    }

    func bootout(label: String) {
        bootedOut.append(label)
    }

    func pid(label _: String) -> Int32? {
        runningPid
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

    func testLaunchWritesThePlistAndReloadsTheAgent() throws {
        let tmp = URL(fileURLWithPath: NSTemporaryDirectory()).appendingPathComponent(UUID().uuidString)
        let agents = tmp.appendingPathComponent("LaunchAgents")
        let logs = tmp.appendingPathComponent("Logs")
        defer { try? FileManager.default.removeItem(at: tmp) }

        let fake = FakeLaunchctl()
        fake.runningPid = 4242
        let runner = LaunchdServiceRunner(
            trustedDirectories: [],
            launchAgentsDirectory: agents,
            logDirectory: logs,
            control: fake
        )
        // An absolute executable path resolves verbatim, so no trusted dir is needed.
        let spec = ServiceSpec(service: .sidecar, executable: "/usr/bin/true", arguments: ["listen"])

        let handle = try runner.launch(spec)

        let plistURL = agents.appendingPathComponent("com.doyled-it.sotto.sidecar.plist")
        XCTAssertTrue(FileManager.default.fileExists(atPath: plistURL.path), "plist was not written")
        // Reload is boot-out-then-bootstrap so a stale copy cannot linger.
        XCTAssertEqual(fake.bootedOut, ["com.doyled-it.sotto.sidecar"])
        XCTAssertEqual(fake.bootstrapped.map(\.label), ["com.doyled-it.sotto.sidecar"])
        // The handle reflects launchd's reported pid.
        XCTAssertTrue(handle.isRunning)
        XCTAssertEqual(handle.processIdentifier, 4242)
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
