// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import Foundation
import XCTest

/// `scripts/print-signing-hashes.sh` prints the sha256 of every file the sign phase executes or
/// reads as code, so the ops repo can pin the output and the owner can review any change.
final class PrintSigningHashesTests: XCTestCase {
    private var repoRoot: URL {
        URL(fileURLWithPath: #filePath)
            .deletingLastPathComponent() // PackagingTests
            .deletingLastPathComponent() // Tests
            .deletingLastPathComponent() // mac-app
            .deletingLastPathComponent() // repo root
    }

    private func printHashes() throws -> [String] {
        let process = Process()
        let pipe = Pipe()
        process.executableURL = URL(fileURLWithPath: "/bin/bash")
        process.arguments = [repoRoot.appendingPathComponent("mac-app/scripts/print-signing-hashes.sh").path]
        process.environment = ["PATH": "/usr/bin:/bin"]
        process.currentDirectoryURL = FileManager.default.temporaryDirectory
        process.standardOutput = pipe
        process.standardError = pipe
        try process.run()
        let data = pipe.fileHandleForReading.readDataToEndOfFile()
        process.waitUntilExit()
        XCTAssertEqual(process.terminationStatus, 0)
        return (String(bytes: data, encoding: .utf8) ?? "").split(separator: "\n").map(String.init)
    }

    private func paths(_ lines: [String]) -> [String] {
        lines.map { String($0.dropFirst(66)) }
    }

    func testEachLineIsAHashTwoSpacesAndARepoRelativePathInSortedOrder() throws {
        let lines = try printHashes()
        XCTAssertGreaterThanOrEqual(lines.count, 5)
        for line in lines {
            XCTAssertNotNil(line.range(of: #"^[0-9a-f]{64}  [A-Za-z0-9_./-]+$"#, options: .regularExpression), line)
        }
        let listed = paths(lines)
        XCTAssertEqual(listed, listed.sorted(), "stable order")
        XCTAssertEqual(try printHashes(), lines, "stable output")
    }

    func testTheHashesMatchTheFiles() throws {
        for line in try printHashes() {
            let file = repoRoot.appendingPathComponent(String(line.dropFirst(66)))
            let process = Process()
            let pipe = Pipe()
            process.executableURL = URL(fileURLWithPath: "/usr/bin/shasum")
            process.arguments = ["-a", "256", file.path]
            process.standardOutput = pipe
            try process.run()
            let out = String(bytes: pipe.fileHandleForReading.readDataToEndOfFile(), encoding: .utf8) ?? ""
            process.waitUntilExit()
            XCTAssertEqual(String(out.prefix(64)), String(line.prefix(64)), line)
        }
    }

    func testItCoversEveryFileTheSignPathNamesAndNoBuildOnlyScript() throws {
        let listed = try Set(paths(printHashes()))
        let signScripts = [
            "mac-app/scripts/package.sh", "mac-app/scripts/stage-orchestrator.sh", "app/scripts/sign-apk.sh",
        ]
        for required in signScripts + ["mac-app/Signing/orchestrator.entitlements", "scripts/release-env.sh"] {
            XCTAssertTrue(listed.contains(required), "missing \(required)")
        }

        // Everything a sign-path script names that is a repo script or entitlements file.
        var named = Set<String>()
        for script in signScripts {
            var text = try String(contentsOf: repoRoot.appendingPathComponent(script), encoding: .utf8)
            if script.hasSuffix("package.sh") {
                text = try signPhase(of: text)
            }
            let code = text.split(separator: "\n").filter {
                !$0.trimmingCharacters(in: .whitespaces).hasPrefix("#")
            }.joined(separator: "\n")
            let pattern = try NSRegularExpression(pattern: #"[A-Za-z0-9_-]+\.(sh|entitlements)"#)
            for match in pattern.matches(in: code, range: NSRange(code.startIndex..., in: code)) {
                named.insert((code as NSString).substring(with: match.range))
            }
        }
        XCTAssertTrue(named.contains("stage-orchestrator.sh"), "the parse sees the helper call")
        XCTAssertTrue(named.contains("orchestrator.entitlements"), "the parse sees the entitlements")
        for name in named {
            let hit = listed.contains { $0.hasSuffix("/" + name) }
            let exists = try repoFileExists(named: name)
            XCTAssertTrue(hit || !exists, "the sign path names \(name) but the hashes omit it")
        }
        XCTAssertFalse(listed.contains("mac-app/scripts/build-orchestrator.sh"), "build-only script pinned")
    }

    private func signPhase(of text: String) throws -> String {
        let start = try XCTUnwrap(text.range(of: "\nsign_phase() {\n"))
        let rest = text[start.upperBound...]
        let end = try XCTUnwrap(rest.range(of: "\n}\n"))
        return String(rest[..<end.lowerBound])
    }

    private func repoFileExists(named name: String) throws -> Bool {
        let process = Process()
        let pipe = Pipe()
        process.executableURL = URL(fileURLWithPath: "/usr/bin/git")
        process.arguments = ["-C", repoRoot.path, "ls-files"]
        process.standardOutput = pipe
        try process.run()
        let out = String(bytes: pipe.fileHandleForReading.readDataToEndOfFile(), encoding: .utf8) ?? ""
        process.waitUntilExit()
        return out.split(separator: "\n").contains { $0.hasSuffix("/" + name) || $0 == name }
    }
}
