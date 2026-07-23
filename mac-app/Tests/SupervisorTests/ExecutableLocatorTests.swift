// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import Foundation
@testable import Supervisor
import XCTest

/// Tests for the public "is this helper installed?" lookup.
///
/// First-run onboarding has to answer whether Ollama and the bundled service binaries
/// are actually on this Mac, and it has to answer it with the same rule the runner
/// launches by (trusted directories, never `PATH`), or the check would pass on a
/// binary the supervisor then refuses to run.
final class ExecutableLocatorTests: XCTestCase {
    private var directory: URL!

    override func setUpWithError() throws {
        directory = URL(fileURLWithPath: NSTemporaryDirectory())
            .appendingPathComponent("sotto-locator-\(UUID().uuidString)", isDirectory: true)
        try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
    }

    override func tearDownWithError() throws {
        try? FileManager.default.removeItem(at: directory)
    }

    func testLocatesAnExecutableInATrustedDirectory() throws {
        let tool = try makeExecutable(named: "sotto-orchestrator")
        let locator = ExecutableLocator(trustedDirectories: [directory])

        XCTAssertEqual(locator.locate("sotto-orchestrator"), tool)
        XCTAssertTrue(locator.isInstalled("sotto-orchestrator"))
    }

    func testAMissingExecutableIsNotInstalled() {
        let locator = ExecutableLocator(trustedDirectories: [directory])

        XCTAssertNil(locator.locate("ollama"))
        XCTAssertFalse(locator.isInstalled("ollama"))
    }

    func testANonExecutableFileDoesNotCount() throws {
        let path = directory.appendingPathComponent("ollama")
        try Data().write(to: path)
        let locator = ExecutableLocator(trustedDirectories: [directory])

        // A readable file of the right name is not a runnable helper, and reporting it
        // as installed would send onboarding past a dependency that cannot launch.
        XCTAssertNil(locator.locate("ollama"))
    }

    func testTheFirstTrustedDirectoryWins() throws {
        let second = directory.appendingPathComponent("second", isDirectory: true)
        try FileManager.default.createDirectory(at: second, withIntermediateDirectories: true)
        let preferred = try makeExecutable(named: "ollama")
        try makeExecutable(named: "ollama", in: second)
        let locator = ExecutableLocator(trustedDirectories: [directory, second])

        // Same priority order the runner resolves by: the bundled copy shadows a
        // system one, so the check and the launch agree on which binary is meant.
        XCTAssertEqual(locator.locate("ollama"), preferred)
    }

    func testAnAbsolutePathIsUsedVerbatim() throws {
        let tool = try makeExecutable(named: "sotto-sidecar")
        let locator = ExecutableLocator(trustedDirectories: [])

        XCTAssertEqual(locator.locate(tool.path), tool)
        XCTAssertNil(locator.locate(directory.appendingPathComponent("nope").path))
    }

    @discardableResult
    private func makeExecutable(named name: String, in parent: URL? = nil) throws -> URL {
        let path = (parent ?? directory).appendingPathComponent(name)
        try Data().write(to: path)
        try FileManager.default.setAttributes([.posixPermissions: 0o755], ofItemAtPath: path.path)
        return path
    }
}
