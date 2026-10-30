// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

@testable import Supervisor
import XCTest

/// Tests that the orchestrator finds the evaluation data the app bundle ships (#418).
///
/// A packaged orchestrator is not a source checkout, so it reads the packaged model
/// comparison only from `SOTTO_EVAL_DATA_DIR`. The supervisor sets that variable to the
/// `EvalData` directory `package.sh` stages under `Contents/Resources`, resolved from the
/// running app's bundle, and leaves it unset when the bundle carries none (a development
/// build), so the orchestrator falls back to its own source tree.
final class EvalDataDirectoryTests: XCTestCase {
    private var root: URL!

    override func setUpWithError() throws {
        root = FileManager.default.temporaryDirectory
            .appendingPathComponent("EvalDataDirectoryTests-\(UUID().uuidString)", isDirectory: true)
        try FileManager.default.createDirectory(at: root, withIntermediateDirectories: true)
    }

    override func tearDownWithError() throws {
        try? FileManager.default.removeItem(at: root)
    }

    /// Builds a minimal `.app` bundle, optionally with staged evaluation data.
    private func makeBundle(withEvalData: Bool) throws -> Bundle {
        let app = root.appendingPathComponent("Sotto.app", isDirectory: true)
        let contents = app.appendingPathComponent("Contents", isDirectory: true)
        let resources = contents.appendingPathComponent("Resources", isDirectory: true)
        try FileManager.default.createDirectory(at: resources, withIntermediateDirectories: true)
        let plist: [String: Any] = [
            "CFBundleIdentifier": "com.doyled-it.sotto.tests",
            "CFBundleExecutable": "Sotto",
            "CFBundlePackageType": "APPL",
        ]
        let data = try PropertyListSerialization.data(fromPropertyList: plist, format: .xml, options: 0)
        try data.write(to: contents.appendingPathComponent("Info.plist"))
        if withEvalData {
            let comparison = resources
                .appendingPathComponent(ServiceSpec.evalDataDirectoryName, isDirectory: true)
                .appendingPathComponent("comparison/v1", isDirectory: true)
            try FileManager.default.createDirectory(at: comparison, withIntermediateDirectories: true)
            try Data("{}".utf8).write(to: comparison.appendingPathComponent("comparison.json"))
        }
        return try XCTUnwrap(Bundle(url: app))
    }

    func testTheOrchestratorReadsTheBundledEvalData() throws {
        let bundle = try makeBundle(withEvalData: true)
        let spec = ServiceSpec.default(for: .orchestrator, configuration: .defaults, bundle: bundle)
        let configured = try XCTUnwrap(spec.environment["SOTTO_EVAL_DATA_DIR"])
        let expected = root.appendingPathComponent("Sotto.app/Contents/Resources/EvalData")
        XCTAssertEqual(
            URL(fileURLWithPath: configured).resolvingSymlinksInPath().path,
            expected.resolvingSymlinksInPath().path
        )
        XCTAssertTrue(
            FileManager.default.fileExists(
                atPath: URL(fileURLWithPath: configured)
                    .appendingPathComponent("comparison/v1/comparison.json").path
            ),
            "the variable must name the directory holding comparison/<suite>/comparison.json"
        )
    }

    func testABundleWithoutEvalDataLeavesTheVariableUnset() throws {
        let bundle = try makeBundle(withEvalData: false)
        let spec = ServiceSpec.default(for: .orchestrator, configuration: .defaults, bundle: bundle)
        XCTAssertNil(spec.environment["SOTTO_EVAL_DATA_DIR"])
        XCTAssertNil(ServiceSpec.bundledEvalDataDirectory(in: bundle))
    }

    func testOnlyTheOrchestratorGetsTheVariable() throws {
        let bundle = try makeBundle(withEvalData: true)
        for service in ManagedService.allCases where service != .orchestrator {
            let spec = ServiceSpec.default(for: service, configuration: .defaults, bundle: bundle)
            XCTAssertNil(spec.environment["SOTTO_EVAL_DATA_DIR"], "\(service)")
        }
    }

    func testPackageScriptStagesTheDirectoryTheSupervisorReads() throws {
        let scriptURL = URL(fileURLWithPath: #filePath)
            .deletingLastPathComponent() // SupervisorTests
            .deletingLastPathComponent() // Tests
            .deletingLastPathComponent() // mac-app
            .appendingPathComponent("scripts/package.sh")
        let script = try String(contentsOf: scriptURL, encoding: .utf8)
        let destination = "eval_data_dest=\"$contents_dir/Resources/\(ServiceSpec.evalDataDirectoryName)\""
        XCTAssertTrue(script.contains(destination))
        XCTAssertTrue(script.contains("$eval_data_dest/comparison/$eval_suite_version/comparison.json"))
    }
}
