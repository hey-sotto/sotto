// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

import Foundation
import XCTest

/// `scripts/check-recognizer-bundle.sh` fails a recognizer folder that ships GPL libraries or
/// the model, and passes a clean one.
final class RecognizerBundleCheckTests: XCTestCase {
    private var root: URL!
    private let files = FileManager.default

    private var script: URL {
        URL(fileURLWithPath: #filePath)
            .deletingLastPathComponent() // PackagingTests
            .deletingLastPathComponent() // Tests
            .deletingLastPathComponent() // mac-app
            .appendingPathComponent("scripts/check-recognizer-bundle.sh")
    }

    override func setUpWithError() throws {
        root = files.temporaryDirectory.appendingPathComponent("rec-bundle-\(UUID().uuidString)")
        try files.createDirectory(at: root, withIntermediateDirectories: true)
    }

    override func tearDownWithError() throws {
        try? files.removeItem(at: root)
    }

    private func makeBundle(extra: [String] = [], executable: Bool = true) throws -> URL {
        let bundle = root.appendingPathComponent("sotto-recognizer")
        let internalDir = bundle.appendingPathComponent("_internal")
        try files.createDirectory(at: internalDir, withIntermediateDirectories: true)
        if executable {
            let main = bundle.appendingPathComponent("sotto-recognizer")
            try files.copyItem(at: URL(fileURLWithPath: "/usr/bin/true"), to: main)
        }
        for name in ["libopus.0.dylib"] + extra {
            let url = bundle.appendingPathComponent("_internal/\(name)")
            try files.createDirectory(at: url.deletingLastPathComponent(), withIntermediateDirectories: true)
            try Data("x".utf8).write(to: url)
        }
        return bundle
    }

    private func run(_ bundle: URL) throws -> (status: Int32, output: String) {
        let process = Process()
        process.executableURL = URL(fileURLWithPath: "/bin/bash")
        process.arguments = [script.path, bundle.path]
        let pipe = Pipe()
        process.standardError = pipe
        process.standardOutput = pipe
        try process.run()
        let data = pipe.fileHandleForReading.readDataToEndOfFile()
        process.waitUntilExit()
        return (process.terminationStatus, String(bytes: data, encoding: .utf8) ?? "")
    }

    func testACleanBundlePasses() throws {
        let result = try run(makeBundle())
        XCTAssertEqual(result.status, 0, result.output)
    }

    func testX264AndX265DylibsFailTheBundle() throws {
        for name in ["libx264.165.dylib", "libx265.217.dylib"] {
            let result = try run(makeBundle(extra: [name]))
            XCTAssertEqual(result.status, 1, "\(name) must fail")
            XCTAssertTrue(result.output.contains(name), result.output)
            try files.removeItem(at: root.appendingPathComponent("sotto-recognizer"))
        }
    }

    func testOtherGPLFFmpegAddOnsFailTheBundle() throws {
        let result = try run(makeBundle(extra: ["libpostproc.58.dylib", "libvidstab.1.2.dylib"]))
        XCTAssertEqual(result.status, 1)
        XCTAssertTrue(result.output.contains("libpostproc"))
        XCTAssertTrue(result.output.contains("libvidstab"))
    }

    func testFFmpegLibrariesFailTheBundle() throws {
        let result = try run(makeBundle(extra: ["av/.dylibs/libavcodec.62.dylib", "av/.dylibs/libswresample.6.dylib"]))
        XCTAssertEqual(result.status, 1)
        XCTAssertTrue(result.output.contains("libavcodec"), result.output)
        XCTAssertTrue(result.output.contains("libswresample"), result.output)
    }

    func testABundleWithoutLibopusFails() throws {
        let bundle = try makeBundle()
        try files.removeItem(at: bundle.appendingPathComponent("_internal/libopus.0.dylib"))
        let result = try run(bundle)
        XCTAssertEqual(result.status, 1)
        XCTAssertTrue(result.output.contains("no libopus dylib"), result.output)
    }

    func testTheModelInsideTheBundleFailsIt() throws {
        let bundle = try makeBundle(extra: ["models/encoder.int8.onnx", "models/tokens.txt"])
        let result = try run(bundle)
        XCTAssertEqual(result.status, 1)
        XCTAssertTrue(result.output.contains("speech model"), result.output)
    }

    func testAFolderWithoutTheExecutableFails() throws {
        let result = try run(makeBundle(executable: false))
        XCTAssertEqual(result.status, 1)
        XCTAssertTrue(result.output.contains("no executable sotto-recognizer"))
    }
}
