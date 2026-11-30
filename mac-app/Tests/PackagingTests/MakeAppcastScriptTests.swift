// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import Foundation
@testable import Updater
import XCTest

/// Runs `scripts/make-appcast.sh` against the built `sotto-package`, with a throwaway key and a
/// fake disk image in a temp directory. No real key is made and nothing is written to the repo.
final class MakeAppcastScriptTests: XCTestCase {
    private let macApp = URL(fileURLWithPath: #filePath)
        .deletingLastPathComponent() // PackagingTests
        .deletingLastPathComponent() // Tests
        .deletingLastPathComponent() // mac-app

    private var packager: URL {
        Bundle(for: Self.self).bundleURL.deletingLastPathComponent().appendingPathComponent("sotto-package")
    }

    private struct Run {
        let status: Int32
        let out: String
        let err: String
    }

    private func run(
        _ executable: URL,
        _ arguments: [String],
        environment: [String: String] = [:]
    ) throws -> Run {
        let process = Process()
        process.executableURL = executable
        process.arguments = arguments
        process.environment = ProcessInfo.processInfo.environment.merging(environment) { _, new in new }
        let out = Pipe(), err = Pipe()
        process.standardOutput = out
        process.standardError = err
        try process.run()
        let outData = out.fileHandleForReading.readDataToEndOfFile()
        let errData = err.fileHandleForReading.readDataToEndOfFile()
        process.waitUntilExit()
        return Run(
            status: process.terminationStatus,
            out: String(bytes: outData, encoding: .utf8) ?? "",
            err: String(bytes: errData, encoding: .utf8) ?? ""
        )
    }

    private func scratch() throws -> URL {
        let dir = FileManager.default.temporaryDirectory
            .appendingPathComponent("make-appcast-\(UUID().uuidString)")
        try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        addTeardownBlock { try? FileManager.default.removeItem(at: dir) }
        return dir
    }

    func testTheFeedItemIsSignedAndItsEnclosureIsHTTPS() throws {
        try XCTSkipUnless(FileManager.default.isExecutableFile(atPath: packager.path), "sotto-package not built")
        let dir = try scratch()
        let pair = try run(packager, ["keygen"])
        XCTAssertEqual(pair.status, 0)
        let lines = pair.out.split(separator: "\n").map(String.init)
        let privateKey = try XCTUnwrap(lines.first { $0.hasPrefix("private: ") }).dropFirst(9)
        let publicKey = try XCTUnwrap(lines.first { $0.hasPrefix("public: ") }).dropFirst(8)
        let keyFile = dir.appendingPathComponent("update-key")
        try String(privateKey).write(to: keyFile, atomically: true, encoding: .utf8)
        let dmg = dir.appendingPathComponent("Sotto-9.8.7.dmg")
        let bytes = Data("not a real disk image".utf8)
        try bytes.write(to: dmg)
        let feed = dir.appendingPathComponent("docs/appcast.xml")

        let result = try run(
            macApp.appendingPathComponent("scripts/make-appcast.sh"),
            ["--dmg", dmg.path, "--key", keyFile.path, "--out", feed.path, "--summary", "A test."],
            environment: ["SOTTO_PACKAGE": packager.path]
        )
        XCTAssertEqual(result.status, 0, result.err)

        let xml = try String(contentsOf: feed, encoding: .utf8)
        XCTAssertTrue(xml.contains("sparkle:edSignature="), xml)
        XCTAssertTrue(
            xml.contains(#"url="https://github.com/doyled-it/sotto/releases/download/v9.8.7/Sotto-9.8.7.dmg""#),
            xml
        )
        XCTAssertTrue(xml.contains("length=\"\(bytes.count)\""), xml)
        let items = try AppcastParser.parse(Data(xml.utf8))
        let item = try XCTUnwrap(items.first)
        XCTAssertEqual(item.enclosureURL.scheme, "https")
        XCTAssertTrue(UpdateSignature.isValid(item.signature, for: bytes, publicKey: String(publicKey)))
    }

    func testAKeyInsideTheRepositoryIsRefused() throws {
        let dir = try scratch()
        let dmg = dir.appendingPathComponent("Sotto-1.2.3.dmg")
        try Data("x".utf8).write(to: dmg)
        let repoRoot = macApp.deletingLastPathComponent()
        let key = repoRoot.appendingPathComponent("mac-app/.test-update-key-\(UUID().uuidString)")
        try Data("k".utf8).write(to: key)
        addTeardownBlock { try? FileManager.default.removeItem(at: key) }
        let result = try run(
            macApp.appendingPathComponent("scripts/make-appcast.sh"),
            ["--dmg", dmg.path, "--key", key.path, "--out", dir.appendingPathComponent("a.xml").path]
        )
        XCTAssertNotEqual(result.status, 0)
        XCTAssertTrue(result.err.contains("inside this repository"), result.err)
    }

    func testAPlainHTTPDownloadURLIsRefused() throws {
        let dir = try scratch()
        let dmg = dir.appendingPathComponent("Sotto-1.2.3.dmg")
        let key = dir.appendingPathComponent("k")
        try Data("x".utf8).write(to: dmg)
        try Data("k".utf8).write(to: key)
        let result = try run(
            macApp.appendingPathComponent("scripts/make-appcast.sh"),
            ["--dmg", dmg.path, "--key", key.path, "--url", "http://example.com/a.dmg",
             "--out", dir.appendingPathComponent("a.xml").path]
        )
        XCTAssertNotEqual(result.status, 0)
        XCTAssertTrue(result.err.contains("must be https"), result.err)
    }
}
