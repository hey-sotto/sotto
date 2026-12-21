// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

import Foundation
import XCTest

/// The build phase stages the recognizer folder as regular files only: the sign phase refuses a
/// link, and PyInstaller leaves file symlinks in `_internal`.
final class RecognizerSymlinkStagingTests: PackagingScriptTestCase {
    /// PyInstaller leaves file symlinks in the recognizer's `_internal` (the sherpa-onnx and
    /// onnxruntime dylibs point into `sherpa_onnx/lib`). The build phase must stage them as
    /// regular files, so the sign phase's refusal of links never sees one.
    func testTheBuildPhaseStagesARecognizerSymlinkToAFileInsideTheFolderAsARegularFile() throws {
        let stubs = try makeBuildStubs()
        let internalDir = root.appendingPathComponent("prebuilt/sotto-recognizer/_internal")
        try copyBinary(to: internalDir.appendingPathComponent("sherpa_onnx/lib/libonnxruntime.dylib"))
        try files.createSymbolicLink(
            atPath: internalDir.appendingPathComponent("libonnxruntime.dylib").path,
            withDestinationPath: "sherpa_onnx/lib/libonnxruntime.dylib"
        )
        let result = try run(["build"], path: stubs.path, environment: stubs.environment)
        XCTAssertEqual(result.status, 0, result.output)

        let tar = unsignedDir.appendingPathComponent("sotto-unsigned.tar")
        let listing = try shell("/usr/bin/tar", ["-tvf", tar.path])
        let line = try XCTUnwrap(
            listing.split(separator: "\n").first {
                $0.hasSuffix("sotto-recognizer/_internal/libonnxruntime.dylib")
            },
            listing
        )
        XCTAssertTrue(line.hasPrefix("-"), "the staged entry is a regular file: \(line)")
        let manifest = try String(
            contentsOf: unsignedDir.appendingPathComponent("build-manifest.txt"), encoding: .utf8
        )
        XCTAssertTrue(
            manifest.contains("sotto-recognizer/_internal/libonnxruntime.dylib"),
            "the resolved copy is signed too: \(manifest)"
        )
    }

    func testTheBuildPhaseStillRefusesARecognizerSymlinkThatEscapesTheFolder() throws {
        let stubs = try makeBuildStubs()
        let internalDir = root.appendingPathComponent("prebuilt/sotto-recognizer/_internal")
        try files.createSymbolicLink(
            atPath: internalDir.appendingPathComponent("escape.dylib").path,
            withDestinationPath: "/usr/bin/true"
        )
        let result = try run(["build"], path: stubs.path, environment: stubs.environment)
        XCTAssertNotEqual(result.status, 0, result.output)
        XCTAssertTrue(result.output.contains("symlink") || result.output.contains("non-regular"), result.output)
    }

    func testTheBuildPhaseStillRefusesADanglingOrDirectoryRecognizerSymlink() throws {
        let stubs = try makeBuildStubs()
        let internalDir = root.appendingPathComponent("prebuilt/sotto-recognizer/_internal")
        try files.createDirectory(
            at: internalDir.appendingPathComponent("realdir"), withIntermediateDirectories: true
        )
        for (name, target) in [("dangling.dylib", "missing.dylib"), ("dirlink", "realdir")] {
            let link = internalDir.appendingPathComponent(name)
            try files.createSymbolicLink(atPath: link.path, withDestinationPath: target)
            let result = try run(["build"], path: stubs.path, environment: stubs.environment)
            XCTAssertNotEqual(result.status, 0, "\(name): \(result.output)")
            XCTAssertTrue(
                result.output.contains("symlink") || result.output.contains("non-regular"),
                "\(name): \(result.output)"
            )
            try files.removeItem(at: link)
            try? files.removeItem(at: root.appendingPathComponent("dist"))
        }
    }
}
