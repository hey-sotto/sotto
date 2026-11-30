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

    private let signingPaths = [
        "app/scripts/sign-apk.sh", "mac-app/Signing/orchestrator.entitlements",
        "mac-app/scripts/package.sh", "mac-app/scripts/stage-orchestrator.sh", "scripts/release-env.sh",
    ]

    private var scratch: URL!

    override func setUpWithError() throws {
        scratch = FileManager.default.temporaryDirectory.appendingPathComponent("hashes-\(UUID().uuidString)")
        try FileManager.default.createDirectory(at: scratch, withIntermediateDirectories: true)
    }

    override func tearDownWithError() throws {
        try? FileManager.default.removeItem(at: scratch)
    }

    /// A trusted copy of the script, living outside any checkout, like the ops repo's own.
    private func trustedScript() throws -> URL {
        let copy = scratch.appendingPathComponent("trusted/print-signing-hashes.sh")
        try FileManager.default.createDirectory(
            at: copy.deletingLastPathComponent(), withIntermediateDirectories: true
        )
        if !FileManager.default.fileExists(atPath: copy.path) {
            try FileManager.default.copyItem(
                at: repoRoot.appendingPathComponent("mac-app/scripts/print-signing-hashes.sh"), to: copy
            )
        }
        return copy
    }

    private func run(checkout: URL) throws -> (status: Int32, output: String) {
        let process = Process()
        let pipe = Pipe()
        process.executableURL = URL(fileURLWithPath: "/bin/bash")
        process.arguments = try [trustedScript().path, checkout.path]
        process.environment = ["PATH": "/usr/bin:/bin"]
        process.currentDirectoryURL = FileManager.default.temporaryDirectory
        process.standardOutput = pipe
        process.standardError = pipe
        try process.run()
        let data = pipe.fileHandleForReading.readDataToEndOfFile()
        process.waitUntilExit()
        return (process.terminationStatus, String(bytes: data, encoding: .utf8) ?? "")
    }

    /// A checkout holding only the signing files, copied from this repository.
    private func makeCheckout(named name: String) throws -> URL {
        let checkout = scratch.appendingPathComponent(name)
        for path in signingPaths {
            let destination = checkout.appendingPathComponent(path)
            try FileManager.default.createDirectory(
                at: destination.deletingLastPathComponent(), withIntermediateDirectories: true
            )
            try FileManager.default.copyItem(at: repoRoot.appendingPathComponent(path), to: destination)
        }
        return checkout
    }

    private func printHashes() throws -> [String] {
        let result = try run(checkout: repoRoot)
        XCTAssertEqual(result.status, 0, result.output)
        return result.output.split(separator: "\n").map(String.init)
    }

    func testItHashesTheFilesInTheCheckoutItIsGivenNotItsOwnTree() throws {
        let one = try makeCheckout(named: "one")
        let two = try makeCheckout(named: "two")
        let before = try run(checkout: one)
        XCTAssertEqual(before.status, 0, before.output)
        XCTAssertEqual(try run(checkout: two).output, before.output)
        let target = two.appendingPathComponent("mac-app/scripts/stage-orchestrator.sh")
        try Data("# changed\n".utf8).write(to: target)
        let after = try run(checkout: two)
        XCTAssertEqual(after.status, 0, after.output)
        XCTAssertNotEqual(after.output, before.output, "the hash must follow the given tree")
        XCTAssertEqual(try run(checkout: one).output, before.output, "the other tree is untouched")
    }

    func testASymlinkedSigningFileIsRefusedEvenWithIdenticalContent() throws {
        let checkout = try makeCheckout(named: "linked")
        let target = scratch.appendingPathComponent("elsewhere-stage.sh")
        let file = checkout.appendingPathComponent("mac-app/scripts/stage-orchestrator.sh")
        try FileManager.default.moveItem(at: file, to: target)
        try FileManager.default.createSymbolicLink(at: file, withDestinationURL: target)
        let result = try run(checkout: checkout)
        XCTAssertNotEqual(result.status, 0, result.output)
        XCTAssertTrue(result.output.contains("symlink"), result.output)
    }

    func testASymlinkedParentDirectoryIsRefused() throws {
        let checkout = try makeCheckout(named: "linked-dir")
        let dir = checkout.appendingPathComponent("mac-app/scripts")
        let moved = scratch.appendingPathComponent("elsewhere-scripts")
        try FileManager.default.moveItem(at: dir, to: moved)
        try FileManager.default.createSymbolicLink(at: dir, withDestinationURL: moved)
        let result = try run(checkout: checkout)
        XCTAssertNotEqual(result.status, 0, result.output)
        XCTAssertTrue(result.output.contains("symlink"), result.output)
    }

    func testAMissingSigningFileAndAMissingArgumentFail() throws {
        let checkout = try makeCheckout(named: "short")
        try FileManager.default.removeItem(at: checkout.appendingPathComponent("scripts/release-env.sh"))
        XCTAssertNotEqual(try run(checkout: checkout).status, 0)
        XCTAssertNotEqual(try run(checkout: scratch.appendingPathComponent("nope")).status, 0)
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
            let pattern = try NSRegularExpression(
                pattern: #"[A-Za-z0-9_-]+\.(sh|py|rb|pl|js|entitlements|plist|env)"#
            )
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
        XCTAssertFalse(try trackedFiles().isEmpty, "git ls-files returned nothing; the check proves nothing")
    }

    func testNoSignPathScriptSourcesAFileTheHashesOmit() throws {
        let listed = try Set(paths(printHashes()))
        let scripts = ["mac-app/scripts/package.sh", "mac-app/scripts/stage-orchestrator.sh", "app/scripts/sign-apk.sh"]
        for script in scripts {
            let text = try String(contentsOf: repoRoot.appendingPathComponent(script), encoding: .utf8)
            for line in text.split(separator: "\n") {
                let trimmed = line.trimmingCharacters(in: .whitespaces)
                guard trimmed.hasPrefix("source ") || trimmed.hasPrefix(". ") else { continue }
                XCTFail("\(script) sources a file (\(trimmed)); pin it in print-signing-hashes.sh: \(listed)")
            }
        }
    }

    private func signPhase(of text: String) throws -> String {
        let start = try XCTUnwrap(text.range(of: "\nsign_phase() {\n"))
        let rest = text[start.upperBound...]
        let end = try XCTUnwrap(rest.range(of: "\n}\n"))
        return String(rest[..<end.lowerBound])
    }

    private func repoFileExists(named name: String) throws -> Bool {
        try trackedFiles().contains { $0.hasSuffix("/" + name) || $0 == name }
    }

    private func trackedFiles() throws -> [String] {
        let process = Process()
        let pipe = Pipe()
        process.executableURL = URL(fileURLWithPath: "/usr/bin/git")
        process.arguments = ["-C", repoRoot.path, "ls-files"]
        process.standardOutput = pipe
        try process.run()
        let out = String(bytes: pipe.fileHandleForReading.readDataToEndOfFile(), encoding: .utf8) ?? ""
        process.waitUntilExit()
        return out.split(separator: "\n").map(String.init)
    }
}
