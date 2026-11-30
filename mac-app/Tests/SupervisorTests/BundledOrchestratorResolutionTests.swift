// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import Foundation
@testable import Supervisor
import XCTest

/// The orchestrator ships as a PyInstaller onedir folder at
/// `Contents/Resources/sotto-orchestrator/`, so the runner must resolve it there, ahead of
/// every other trusted directory, while the sidecar keeps resolving from `Contents/MacOS`.
final class BundledOrchestratorResolutionTests: XCTestCase {
    private var root: URL!

    override func setUpWithError() throws {
        root = FileManager.default.temporaryDirectory
            .appendingPathComponent("bundled-orchestrator-\(UUID().uuidString)")
        try FileManager.default.createDirectory(at: root, withIntermediateDirectories: true)
    }

    override func tearDownWithError() throws {
        try? FileManager.default.removeItem(at: root)
    }

    private func makeExecutable(_ name: String, in directory: URL) throws -> URL {
        try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
        let url = directory.appendingPathComponent(name)
        try Data("#!/bin/sh\n".utf8).write(to: url)
        try FileManager.default.setAttributes([.posixPermissions: 0o755], ofItemAtPath: url.path)
        return url
    }

    func testTheBundledOrchestratorFolderIsTheFirstTrustedDirectory() {
        let bundle = root.appendingPathComponent("Sotto.app")
        let directories = ProcessServiceRunner.trustedDirectories(forBundleAt: bundle)
        XCTAssertEqual(
            directories.first?.path,
            bundle.appendingPathComponent("Contents/Resources/sotto-orchestrator").path
        )
        XCTAssertEqual(
            directories.dropFirst().first?.path,
            bundle.appendingPathComponent("Contents/MacOS").path,
            "the sidecar still resolves from Contents/MacOS"
        )
    }

    func testTheFolderBuildShadowsAStrayCopyInMacOS() throws {
        let bundle = root.appendingPathComponent("Sotto.app")
        let helper = try makeExecutable(
            "sotto-orchestrator",
            in: bundle.appendingPathComponent("Contents/Resources/sotto-orchestrator")
        )
        _ = try makeExecutable("sotto-orchestrator", in: bundle.appendingPathComponent("Contents/MacOS"))
        let locator = ExecutableLocator(
            trustedDirectories: ProcessServiceRunner.trustedDirectories(forBundleAt: bundle)
        )
        XCTAssertEqual(locator.locate("sotto-orchestrator")?.path, helper.path)
    }

    func testTheSidecarStillResolvesFromContentsMacOS() throws {
        let bundle = root.appendingPathComponent("Sotto.app")
        let sidecar = try makeExecutable("sotto-sidecar", in: bundle.appendingPathComponent("Contents/MacOS"))
        let locator = ExecutableLocator(
            trustedDirectories: ProcessServiceRunner.trustedDirectories(forBundleAt: bundle)
        )
        XCTAssertEqual(locator.locate("sotto-sidecar")?.path, sidecar.path)
    }

    func testTheTrustedListIncludesTheOfficialOllamaAppFolder() {
        let paths = ProcessServiceRunner.trustedDirectories(forBundleAt: root.appendingPathComponent("Sotto.app"))
            .map(\.path)
        XCTAssertTrue(paths.contains(ProcessServiceRunner.ollamaAppDirectory.path))
        XCTAssertEqual(ProcessServiceRunner.ollamaAppDirectory.path, "/Applications/Ollama.app/Contents/Resources")
    }

    func testALocatorFindsOllamaInAFakeOfficialAppFolder() throws {
        let fakeApp = root.appendingPathComponent("Ollama.app/Contents/Resources", isDirectory: true)
        let ollama = try makeExecutable("ollama", in: fakeApp)
        let locator = ExecutableLocator(trustedDirectories: [root.appendingPathComponent("empty"), fakeApp])
        XCTAssertEqual(locator.locate("ollama")?.path, ollama.path)
    }

    func testTheDefaultListLeadsWithTheMainBundlesResourcesFolder() {
        XCTAssertEqual(
            ProcessServiceRunner.defaultTrustedDirectories.first?.lastPathComponent,
            "sotto-orchestrator"
        )
    }

    func testStagingScriptStagesExactlyWhereTheRunnerLooks() throws {
        let script = URL(fileURLWithPath: #filePath)
            .deletingLastPathComponent().deletingLastPathComponent().deletingLastPathComponent()
            .appendingPathComponent("scripts/stage-orchestrator.sh")
        let source = try String(contentsOf: script, encoding: .utf8)
        let relative = ProcessServiceRunner.bundledOrchestratorDirectory
        XCTAssertTrue(source.contains(relative.replacingOccurrences(of: "Contents/", with: "")))
    }
}
