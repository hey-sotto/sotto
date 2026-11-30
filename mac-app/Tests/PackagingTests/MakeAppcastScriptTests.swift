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
        try FileManager.default.setAttributes([.posixPermissions: 0o600], ofItemAtPath: keyFile.path)
        let dmg = dir.appendingPathComponent("Sotto-9.8.7.dmg")
        let bytes = Data("not a real disk image".utf8)
        try bytes.write(to: dmg)
        let feed = dir.appendingPathComponent("docs/appcast.xml")

        let result = try run(
            macApp.appendingPathComponent("scripts/make-appcast.sh"),
            ["--dmg", dmg.path, "--key", keyFile.path, "--public-key", String(publicKey),
             "--out", feed.path, "--summary", "A test."],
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

    /// Makes a real key pair in `dir` and returns the key file (mode `mode`) and the public half.
    private func makeKey(in dir: URL, mode: Int = 0o600, name: String = "update-key") throws -> (URL, String) {
        let pair = try run(packager, ["keygen"])
        let lines = pair.out.split(separator: "\n").map(String.init)
        let privateKey = try XCTUnwrap(lines.first { $0.hasPrefix("private: ") }).dropFirst(9)
        let publicKey = try XCTUnwrap(lines.first { $0.hasPrefix("public: ") }).dropFirst(8)
        let file = dir.appendingPathComponent(name)
        try String(privateKey).write(to: file, atomically: true, encoding: .utf8)
        try FileManager.default.setAttributes([.posixPermissions: mode], ofItemAtPath: file.path)
        return (file, String(publicKey))
    }

    private func appcast(_ dir: URL, key: URL, publicKey: String?, environment: [String: String] = [:]) throws -> Run {
        let dmg = dir.appendingPathComponent("Sotto-1.2.3.dmg")
        try Data("x".utf8).write(to: dmg)
        var args = ["--dmg", dmg.path, "--key", key.path, "--out", dir.appendingPathComponent("a.xml").path]
        if let publicKey {
            args += ["--public-key", publicKey]
        }
        return try run(
            macApp.appendingPathComponent("scripts/make-appcast.sh"),
            args,
            environment: environment.merging(["SOTTO_PACKAGE": packager.path]) { mine, _ in mine }
        )
    }

    func testAKeyReadableByGroupOrOthersIsRefused() throws {
        try XCTSkipUnless(FileManager.default.isExecutableFile(atPath: packager.path), "sotto-package not built")
        let dir = try scratch()
        let (key, pub) = try makeKey(in: dir, mode: 0o644)
        let result = try appcast(dir, key: key, publicKey: pub)
        XCTAssertNotEqual(result.status, 0)
        XCTAssertTrue(result.err.contains("readable by group or others"), result.err)
        XCTAssertFalse(FileManager.default.fileExists(atPath: dir.appendingPathComponent("a.xml").path))
    }

    func testAKeyInsideAnyGitWorkTreeIsRefused() throws {
        try XCTSkipUnless(FileManager.default.isExecutableFile(atPath: packager.path), "sotto-package not built")
        let dir = try scratch()
        let other = dir.appendingPathComponent("another-clone")
        try FileManager.default.createDirectory(at: other, withIntermediateDirectories: true)
        let gitInit = try run(URL(fileURLWithPath: "/usr/bin/git"), ["-C", other.path, "init", "--quiet"])
        XCTAssertEqual(gitInit.status, 0, gitInit.err)
        let (key, pub) = try makeKey(in: other)
        let result = try appcast(dir, key: key, publicKey: pub)
        XCTAssertNotEqual(result.status, 0)
        XCTAssertTrue(result.err.contains("git work tree"), result.err)
    }

    func testASymlinkedKeyIsCheckedOnItsTarget() throws {
        try XCTSkipUnless(FileManager.default.isExecutableFile(atPath: packager.path), "sotto-package not built")
        let dir = try scratch()
        let real = dir.appendingPathComponent("real")
        try FileManager.default.createDirectory(at: real, withIntermediateDirectories: true)
        let (target, pub) = try makeKey(in: real)
        let link = dir.appendingPathComponent("link-key")
        try FileManager.default.createSymbolicLink(at: link, withDestinationURL: target)
        let result = try appcast(dir, key: link, publicKey: pub)
        XCTAssertEqual(result.status, 0, result.err)
    }

    func testASymlinkToAGroupReadableKeyNamesTheTarget() throws {
        try XCTSkipUnless(FileManager.default.isExecutableFile(atPath: packager.path), "sotto-package not built")
        let dir = try scratch()
        let real = dir.appendingPathComponent("real")
        try FileManager.default.createDirectory(at: real, withIntermediateDirectories: true)
        let (target, pub) = try makeKey(in: real, mode: 0o644)
        let link = dir.appendingPathComponent("link-key")
        try FileManager.default.createSymbolicLink(at: link, withDestinationURL: target)
        let result = try appcast(dir, key: link, publicKey: pub)
        XCTAssertNotEqual(result.status, 0)
        XCTAssertTrue(result.err.contains("readable by group or others (mode 644)"), result.err)
        XCTAssertTrue(result.err.contains("real/update-key"), result.err)
    }

    func testASymlinkIntoAGitWorkTreeIsRefused() throws {
        try XCTSkipUnless(FileManager.default.isExecutableFile(atPath: packager.path), "sotto-package not built")
        let dir = try scratch()
        let other = dir.appendingPathComponent("another-clone")
        try FileManager.default.createDirectory(at: other, withIntermediateDirectories: true)
        let gitInit = try run(URL(fileURLWithPath: "/usr/bin/git"), ["-C", other.path, "init", "--quiet"])
        XCTAssertEqual(gitInit.status, 0, gitInit.err)
        let (target, pub) = try makeKey(in: other)
        let outside = dir.appendingPathComponent("outside")
        try FileManager.default.createDirectory(at: outside, withIntermediateDirectories: true)
        let link = outside.appendingPathComponent("link-key")
        try FileManager.default.createSymbolicLink(at: link, withDestinationURL: target)
        let result = try appcast(outside, key: link, publicKey: pub)
        XCTAssertNotEqual(result.status, 0)
        XCTAssertTrue(result.err.contains("git work tree"), result.err)
    }

    func testAGitErrorFailsClosed() throws {
        try XCTSkipUnless(FileManager.default.isExecutableFile(atPath: packager.path), "sotto-package not built")
        let dir = try scratch()
        let (key, pub) = try makeKey(in: dir)
        let bin = dir.appendingPathComponent("bin")
        try FileManager.default.createDirectory(at: bin, withIntermediateDirectories: true)
        let fake = bin.appendingPathComponent("git")
        try "#!/bin/sh\necho 'fatal: detected dubious ownership in repository' >&2\nexit 128\n"
            .write(to: fake, atomically: true, encoding: .utf8)
        try FileManager.default.setAttributes([.posixPermissions: 0o755], ofItemAtPath: fake.path)
        let path = bin.path + ":" + (ProcessInfo.processInfo.environment["PATH"] ?? "/usr/bin:/bin")
        let result = try appcast(dir, key: key, publicKey: pub, environment: ["PATH": path])
        XCTAssertNotEqual(result.status, 0)
        XCTAssertTrue(result.err.contains("could not check"), result.err)
    }

    func testASignatureThatDoesNotMatchThePublicKeyIsRefused() throws {
        try XCTSkipUnless(FileManager.default.isExecutableFile(atPath: packager.path), "sotto-package not built")
        let dir = try scratch()
        let (key, _) = try makeKey(in: dir)
        let wrong = try makeKey(in: dir, name: "other-key").1
        let result = try appcast(dir, key: key, publicKey: wrong)
        XCTAssertNotEqual(result.status, 0)
        XCTAssertTrue(result.err.contains("does not match the public key"), result.err)
        XCTAssertFalse(FileManager.default.fileExists(atPath: dir.appendingPathComponent("a.xml").path))
    }

    func testThePublicKeyCanComeFromTheEnvironment() throws {
        try XCTSkipUnless(FileManager.default.isExecutableFile(atPath: packager.path), "sotto-package not built")
        let dir = try scratch()
        let (key, pub) = try makeKey(in: dir)
        let result = try appcast(dir, key: key, publicKey: nil, environment: ["SOTTO_UPDATE_PUBLIC_KEY": pub])
        XCTAssertEqual(result.status, 0, result.err)
    }

    func testNoPublicKeyIsRefused() throws {
        try XCTSkipUnless(FileManager.default.isExecutableFile(atPath: packager.path), "sotto-package not built")
        let dir = try scratch()
        let (key, _) = try makeKey(in: dir)
        let result = try appcast(dir, key: key, publicKey: nil, environment: ["SOTTO_UPDATE_PUBLIC_KEY": ""])
        XCTAssertNotEqual(result.status, 0)
        XCTAssertTrue(result.err.contains("public key"), result.err)
    }
}
