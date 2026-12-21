// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

@testable import Supervisor
import XCTest

/// The Mac recognizer (the speech model through sherpa-onnx) as a supervised, opt-in service.
final class RecognizerServiceTests: XCTestCase {
    func testRecognizerIsOptionalAndOutOfTheDefaultFleet() {
        XCTAssertFalse(ManagedService.recognizer.isRequired)
        let covered = Set(ServiceSpec.defaults.map(\.service))
        XCTAssertFalse(covered.contains(.recognizer))
    }

    func testSpecLaunchesTheBundledRecognizerOnLoopbackWithItsModelDirectory() throws {
        let spec = ServiceSpec.default(for: .recognizer)
        XCTAssertEqual(spec.executable, "sotto-recognizer")
        XCTAssertTrue(spec.arguments.isEmpty)
        XCTAssertEqual(
            spec.environment["SOTTO_RECOGNIZER_MODEL_DIR"],
            RecognizerModel.installDirectory.path
        )
        XCTAssertEqual(spec.environment["SOTTO_RECOGNIZER_PORT"], "8001")
        // Only these two: the service has no bind-host setting and the app sets no tuning.
        XCTAssertEqual(Set(spec.environment.keys), ["SOTTO_RECOGNIZER_MODEL_DIR", "SOTTO_RECOGNIZER_PORT"])
        XCTAssertEqual(spec.readiness, try .http(XCTUnwrap(URL(string: "http://127.0.0.1:8001/health"))))
        XCTAssertGreaterThanOrEqual(spec.readinessTimeout, 60)
        XCTAssertFalse(spec.adoptExternal)
    }

    func testFleetIncludesTheRecognizerOnlyWhenMacTranscriptionIsOn() {
        let without = ServiceSpec.defaults(configuration: .defaults, macTranscription: false).map(\.service)
        XCTAssertFalse(without.contains(.recognizer))
        let with = ServiceSpec.defaults(configuration: .defaults, macTranscription: true).map(\.service)
        XCTAssertEqual(with.last, .recognizer)
        XCTAssertEqual(Set(with.dropLast()), Set(ManagedService.requiredServices))
    }

    func testLaunchdAgentWritesOnlyTheTwoLogFilesAndPassesNoRequestCarryingValue() throws {
        // launchd writes only what the process prints; the recognizer prints counts
        // (server/stt/CLAUDE.md), and the agent adds no request capture of its own.
        let spec = ServiceSpec.default(for: .recognizer)
        let data = try LaunchdServiceRunner.renderPlist(
            label: LaunchdServiceRunner.label(for: .recognizer),
            executablePath: "/x/sotto-recognizer",
            arguments: spec.arguments,
            environment: spec.environment,
            logPaths: (out: "/logs/recognizer.out.log", err: "/logs/recognizer.err.log")
        )
        let plist = try XCTUnwrap(
            PropertyListSerialization.propertyList(from: data, format: nil) as? [String: Any]
        )
        XCTAssertEqual(plist["Label"] as? String, "com.doyled-it.sotto.recognizer")
        XCTAssertEqual(plist["KeepAlive"] as? Bool, true)
        XCTAssertEqual(plist["StandardOutPath"] as? String, "/logs/recognizer.out.log")
        XCTAssertEqual(plist["StandardErrorPath"] as? String, "/logs/recognizer.err.log")
        // No argument, and only the two config variables (a model folder and a loopback port):
        // nothing in the plist can hold audio, text or a request.
        XCTAssertEqual(plist["ProgramArguments"] as? [String], ["/x/sotto-recognizer"])
        let environment = try XCTUnwrap(plist["EnvironmentVariables"] as? [String: String])
        XCTAssertEqual(Set(environment.keys), ["SOTTO_RECOGNIZER_MODEL_DIR", "SOTTO_RECOGNIZER_PORT"])
        XCTAssertEqual(environment["SOTTO_RECOGNIZER_PORT"], "8001")
        XCTAssertTrue(try XCTUnwrap(environment["SOTTO_RECOGNIZER_MODEL_DIR"]).hasSuffix(RecognizerModel.directoryName))
        // The agent taps no other stream: no stdin file, socket or watched path.
        let allowed: Set = [
            "Label", "ProgramArguments", "RunAtLoad", "KeepAlive", "ThrottleInterval",
            "EnvironmentVariables", "StandardOutPath", "StandardErrorPath",
        ]
        XCTAssertTrue(Set(plist.keys).isSubset(of: allowed))
    }

    func testDisplayNameDoesNotNameAModelVersion() {
        let name = ManagedService.recognizer.displayName
        XCTAssertFalse(name.contains("v2"))
        XCTAssertFalse(name.contains("V3"))
        XCTAssertFalse(name.lowercased().contains("neural engine"))
    }
}

final class RecognizerAgentRemovalTests: XCTestCase {
    func testRemovingTheAgentDeletesItsPlistSoItDoesNotReturnAtLogin() throws {
        let directory = FileManager.default.temporaryDirectory
            .appendingPathComponent("agents-\(UUID().uuidString)", isDirectory: true)
        try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: directory) }
        let plist = directory.appendingPathComponent("com.doyled-it.sotto.recognizer.plist")
        let other = directory.appendingPathComponent("com.doyled-it.sotto.sidecar.plist")
        try Data().write(to: plist)
        try Data().write(to: other)

        LaunchdServiceRunner.removeAgentPlist(for: .recognizer, in: directory)

        XCTAssertFalse(FileManager.default.fileExists(atPath: plist.path))
        XCTAssertTrue(FileManager.default.fileExists(atPath: other.path))
    }
}
