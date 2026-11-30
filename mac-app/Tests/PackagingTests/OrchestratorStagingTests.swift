// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import Foundation
import XCTest

/// Drives `scripts/stage-orchestrator.sh`, the step `package.sh` runs to stage and sign the
/// bundled orchestrator, against a fake PyInstaller onedir folder. Signing is ad-hoc (or a
/// logging stub), never a real identity.
final class OrchestratorStagingTests: XCTestCase {
    private var root: URL!
    private let fm = FileManager.default

    private var scripts: URL {
        URL(fileURLWithPath: #filePath)
            .deletingLastPathComponent() // PackagingTests
            .deletingLastPathComponent() // Tests
            .deletingLastPathComponent() // mac-app
            .appendingPathComponent("scripts")
    }

    private var entitlements: URL {
        scripts.deletingLastPathComponent().appendingPathComponent("Signing/orchestrator.entitlements")
    }

    override func setUpWithError() throws {
        root = fm.temporaryDirectory.appendingPathComponent("stage-orch-\(UUID().uuidString)")
        try fm.createDirectory(at: root, withIntermediateDirectories: true)
    }

    override func tearDownWithError() throws {
        try? fm.removeItem(at: root)
    }

    /// A onedir-shaped folder: the executable, a dylib and an extension module nested at
    /// different depths, and a data file. The Mach-O files are copies of a system binary.
    private func makeFolderBuild() throws -> URL {
        let folder = root.appendingPathComponent("build/sotto-orchestrator")
        let internalDir = folder.appendingPathComponent("_internal")
        let deep = internalDir.appendingPathComponent("pkg/sub")
        try fm.createDirectory(at: deep, withIntermediateDirectories: true)
        for url in [
            folder.appendingPathComponent("sotto-orchestrator"),
            internalDir.appendingPathComponent("libpython.dylib"),
            deep.appendingPathComponent("ext.so"),
        ] {
            try fm.copyItem(at: URL(fileURLWithPath: "/usr/bin/true"), to: url)
        }
        try Data("{}".utf8).write(to: internalDir.appendingPathComponent("data.json"))
        return folder
    }

    @discardableResult
    private func stage(
        source: URL, contents: URL, environment: [String: String] = [:]
    ) throws -> (status: Int32, output: String) {
        let process = Process()
        let pipe = Pipe()
        process.executableURL = URL(fileURLWithPath: "/bin/bash")
        process.arguments = [
            scripts.appendingPathComponent("stage-orchestrator.sh").path,
            source.path, contents.path, entitlements.path,
        ]
        process.environment = ["PATH": "/usr/bin:/bin"].merging(environment) { _, new in new }
        process.standardOutput = pipe
        process.standardError = pipe
        try process.run()
        let data = pipe.fileHandleForReading.readDataToEndOfFile()
        process.waitUntilExit()
        return (process.terminationStatus, String(bytes: data, encoding: .utf8) ?? "")
    }

    func testAFolderBuildIsStagedWholeUnderResources() throws {
        let contents = root.appendingPathComponent("Sotto.app/Contents")
        let result = try stage(source: makeFolderBuild(), contents: contents)
        XCTAssertEqual(result.status, 0, result.output)
        let helper = contents.appendingPathComponent("Resources/sotto-orchestrator")
        XCTAssertTrue(fm.isExecutableFile(atPath: helper.appendingPathComponent("sotto-orchestrator").path))
        XCTAssertTrue(fm.fileExists(atPath: helper.appendingPathComponent("_internal/libpython.dylib").path))
        XCTAssertTrue(fm.fileExists(atPath: helper.appendingPathComponent("_internal/pkg/sub/ext.so").path))
        XCTAssertTrue(fm.fileExists(atPath: helper.appendingPathComponent("_internal/data.json").path))
        XCTAssertFalse(fm.fileExists(atPath: contents.appendingPathComponent("MacOS/sotto-orchestrator").path))
        XCTAssertTrue(result.output.contains("folder build"), "the output says which source it staged")
    }

    func testASingleBinaryOverrideKeepsTheMacOSLocation() throws {
        let binary = root.appendingPathComponent("prebuilt-orchestrator")
        try fm.copyItem(at: URL(fileURLWithPath: "/usr/bin/true"), to: binary)
        let contents = root.appendingPathComponent("Sotto.app/Contents")
        let result = try stage(source: binary, contents: contents)
        XCTAssertEqual(result.status, 0, result.output)
        XCTAssertTrue(fm.isExecutableFile(atPath: contents.appendingPathComponent("MacOS/sotto-orchestrator").path))
        XCTAssertFalse(fm.fileExists(atPath: contents.appendingPathComponent("Resources").path))
        XCTAssertTrue(result.output.contains("single binary"), "the output says which source it staged")
    }

    func testAFolderWithoutTheExecutableFailsLoudly() throws {
        let empty = root.appendingPathComponent("empty")
        try fm.createDirectory(at: empty, withIntermediateDirectories: true)
        let result = try stage(source: empty, contents: root.appendingPathComponent("Contents"))
        XCTAssertNotEqual(result.status, 0)
        XCTAssertTrue(result.output.contains("sotto-orchestrator"))
    }

    func testSigningRunsInsideOutWithTheEntitlementsOnTheMainExecutableOnly() throws {
        let log = root.appendingPathComponent("codesign.log")
        let stub = root.appendingPathComponent("codesign-stub.sh")
        try Data("#!/bin/bash\necho \"$*\" >> \"\(log.path)\"\n".utf8).write(to: stub)
        try fm.setAttributes([.posixPermissions: 0o755], ofItemAtPath: stub.path)

        let contents = root.appendingPathComponent("Sotto.app/Contents")
        let result = try stage(
            source: makeFolderBuild(), contents: contents,
            environment: ["CODESIGN": stub.path, "SOTTO_CODESIGN_IDENTITY": "Developer ID Application: Test"]
        )
        XCTAssertEqual(result.status, 0, result.output)

        let lines = try String(contentsOf: log, encoding: .utf8).split(separator: "\n").map(String.init)
        XCTAssertEqual(lines.count, 3, "every Mach-O is signed once: \(lines)")
        XCTAssertTrue(lines[0].hasSuffix("_internal/pkg/sub/ext.so"), "deepest first: \(lines)")
        XCTAssertTrue(lines[1].hasSuffix("_internal/libpython.dylib"), "\(lines)")
        XCTAssertTrue(lines[2].hasSuffix("Resources/sotto-orchestrator/sotto-orchestrator"), "main last: \(lines)")
        for line in lines {
            XCTAssertTrue(line.contains("--options runtime"), line)
            XCTAssertTrue(line.contains("--timestamp"), line)
            XCTAssertTrue(line.contains("--sign Developer ID Application: Test"), line)
        }
        XCTAssertFalse(lines[0].contains("--entitlements"))
        XCTAssertFalse(lines[1].contains("--entitlements"))
        XCTAssertTrue(lines[2].contains("--entitlements \(entitlements.path)"), lines[2])
    }

    func testAnAdHocSignatureVerifiesAndCarriesTheThreeEntitlements() throws {
        let contents = root.appendingPathComponent("Sotto.app/Contents")
        let result = try stage(source: makeFolderBuild(), contents: contents)
        XCTAssertEqual(result.status, 0, result.output)
        let main = contents.appendingPathComponent("Resources/sotto-orchestrator/sotto-orchestrator").path
        for path in [main, contents.appendingPathComponent("Resources/sotto-orchestrator/_internal/libpython.dylib").path] {
            let verify = try run("/usr/bin/codesign", ["--verify", "--strict", path])
            XCTAssertEqual(verify.status, 0, verify.output)
        }
        let shown = try run("/usr/bin/codesign", ["-d", "--entitlements", "-", main])
        for key in [
            "com.apple.security.cs.allow-jit",
            "com.apple.security.cs.allow-unsigned-executable-memory",
            "com.apple.security.cs.disable-library-validation",
        ] {
            XCTAssertTrue(shown.output.contains(key), "missing \(key)")
        }
        let dylib = try run(
            "/usr/bin/codesign",
            ["-d", "--entitlements", "-", contents.appendingPathComponent("Resources/sotto-orchestrator/_internal/libpython.dylib").path]
        )
        XCTAssertFalse(dylib.output.contains("allow-jit"), "nothing but the main executable gets entitlements")
    }

    func testPackageScriptBuildsTheFolderUnlessOverriddenAndStagesIt() throws {
        let script = try String(contentsOf: scripts.appendingPathComponent("package.sh"), encoding: .utf8)
        XCTAssertTrue(script.contains("build-orchestrator.sh"))
        XCTAssertTrue(script.contains("stage-orchestrator.sh"))
        XCTAssertTrue(script.contains("SOTTO_ORCHESTRATOR_BIN"))
        XCTAssertFalse(script.contains("Skipping orchestrator staging"), "an unset override now builds")
    }

    func testStagingScriptStagesTheDirectoryTheSupervisorResolves() throws {
        let script = try String(contentsOf: scripts.appendingPathComponent("stage-orchestrator.sh"), encoding: .utf8)
        XCTAssertTrue(script.contains("Resources/sotto-orchestrator"))
    }

    private func run(_ tool: String, _ arguments: [String]) throws -> (status: Int32, output: String) {
        let process = Process()
        let pipe = Pipe()
        process.executableURL = URL(fileURLWithPath: tool)
        process.arguments = arguments
        process.standardOutput = pipe
        process.standardError = pipe
        try process.run()
        let data = pipe.fileHandleForReading.readDataToEndOfFile()
        process.waitUntilExit()
        return (process.terminationStatus, String(bytes: data, encoding: .utf8) ?? "")
    }
}
