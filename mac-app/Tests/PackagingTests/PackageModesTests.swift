// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import Foundation
import XCTest

/// Drives `scripts/package.sh build` and `package.sh sign` (the build/sign split) against stub
/// tools. The build phase runs dependency code (swift, cargo, uv) and must never touch signing
/// material; the sign phase touches signing material and must run no dependency code.
final class PackageModesTests: PackagingScriptTestCase {
    func testTheBuildPhaseProducesATarAndAManifestAndNeverTouchesSigningTools() throws {
        let stubs = try makeBuildStubs()
        let result = try run(["build"], path: stubs.path, environment: stubs.environment)
        XCTAssertEqual(result.status, 0, result.output)
        XCTAssertEqual(forbiddenLog, "", "the build phase called a signing tool")

        let tar = unsignedDir.appendingPathComponent("Sotto-unsigned.tar")
        XCTAssertTrue(files.fileExists(atPath: tar.path))
        let manifest = try String(
            contentsOf: unsignedDir.appendingPathComponent("build-manifest.txt"), encoding: .utf8
        )
        let lines = manifest.split(separator: "\n").map(String.init)
        XCTAssertTrue(
            try lines.contains("\(sha256(of: tar))  Sotto-unsigned.tar"), "tar hash line: \(manifest)"
        )
        XCTAssertTrue(
            lines.contains { $0.hasPrefix("macho ") && $0.hasSuffix("Sotto.app/Contents/MacOS/sotto-sidecar") },
            "sidecar Mach-O line: \(manifest)"
        )
        XCTAssertTrue(
            lines.contains { $0.hasPrefix("macho ") && $0.hasSuffix("sotto-orchestrator/_internal/libpython.dylib") },
            "orchestrator dylib line: \(manifest)"
        )
        XCTAssertFalse(manifest.contains("data.json"), "only Mach-O files are listed per file")

        let listing = try shell("/usr/bin/tar", ["-tf", tar.path])
        XCTAssertTrue(listing.contains("Sotto.app/Contents/Info.plist"), listing)
        XCTAssertTrue(listing.contains("Sotto.app/Contents/Resources/sotto-orchestrator/_internal/data.json"), listing)
        XCTAssertTrue(listing.contains("Sotto.app/Contents/Resources/EvalData/suite_version"), listing)
    }

    func testTheBuildPhaseSourceNamesNoSigningMaterial() throws {
        let body = try functionBody("build_phase")
        for needle in [
            "SOTTO_CODESIGN", "SOTTO_NOTARY", "SOTTO_SIGN", "codesign", "security ", "keychain",
            "notarytool", "stapler", "hdiutil", "spctl", "stage-orchestrator",
        ] {
            XCTAssertFalse(body.contains(needle), "build_phase mentions \(needle)")
        }
    }

    // MARK: sign phase

    func testTheSignPhaseSignsInsideOutAndRunsNoDependencyCode() throws {
        let stubs = try makeSignStubs()
        let input = try makeUnsignedTar()
        let result = try run(["sign", "--input", input.tar.path, "--sha256", input.sha], path: stubs.path)
        XCTAssertEqual(result.status, 0, result.output)
        XCTAssertEqual(forbiddenLog, "", "the sign phase ran dependency code")

        let log = try String(contentsOf: stubs.log, encoding: .utf8).split(separator: "\n").map(String.init)
        let lib = try XCTUnwrap(log.firstIndex { $0.hasSuffix("libpython.dylib") })
        let main = try XCTUnwrap(log.firstIndex { $0.hasSuffix("sotto-orchestrator/sotto-orchestrator") })
        let sidecar = try XCTUnwrap(log.firstIndex { $0.hasSuffix("sotto-sidecar") })
        let app = try XCTUnwrap(log.firstIndex { $0.hasSuffix("Sotto.app") })
        let dmg = try XCTUnwrap(log.firstIndex { $0.hasPrefix("hdiutil") })
        XCTAssertLessThan(lib, main)
        XCTAssertLessThan(main, app)
        XCTAssertLessThan(sidecar, app)
        XCTAssertLessThan(app, dmg)
        XCTAssertTrue(log[main].contains("--entitlements"), "only the main executable gets entitlements")
        XCTAssertTrue(log[app].contains("--force"))

        let dist = root.appendingPathComponent("dist")
        XCTAssertTrue(files.fileExists(atPath: dist.appendingPathComponent("Sotto.app/Contents/Info.plist").path))
        XCTAssertTrue(files.fileExists(atPath: dist.appendingPathComponent("Sotto-9.9.9.dmg").path))
    }

    func testAWrongHashFailsBeforeAnythingIsUnpackedOrSigned() throws {
        let stubs = try makeSignStubs()
        let input = try makeUnsignedTar()
        let wrong = String(repeating: "0", count: 64)
        let result = try run(["sign", "--input", input.tar.path, "--sha256", wrong], path: stubs.path)
        XCTAssertNotEqual(result.status, 0, result.output)
        XCTAssertTrue(result.output.contains("sha256"), result.output)
        XCTAssertFalse(files.fileExists(atPath: root.appendingPathComponent("dist").path), "nothing was unpacked")
        XCTAssertFalse(files.fileExists(atPath: stubs.log.path), "no tool ran")
    }

    func testTheSignPhaseRequiresTheHashArgument() throws {
        let stubs = try makeSignStubs()
        let input = try makeUnsignedTar()
        let result = try run(["sign", "--input", input.tar.path], path: stubs.path)
        XCTAssertNotEqual(result.status, 0, result.output)
        XCTAssertFalse(files.fileExists(atPath: root.appendingPathComponent("dist").path))
    }

    func testTheSignPhaseNotarizesWhenSignedForDistributionWithCredentials() throws {
        let stubs = try makeSignStubs()
        let input = try makeUnsignedTar()
        let key = stubs.path.appendingPathComponent("AuthKey.p8")
        try write("not a key", to: key)
        let result = try run(
            ["sign", "--input", input.tar.path, "--sha256", input.sha], path: stubs.path,
            environment: [
                "SOTTO_CODESIGN_IDENTITY": "Sotto Test Identity: Test (ABCDE12345)",
                "SOTTO_NOTARY_KEY": key.path, "SOTTO_NOTARY_KEY_ID": "KEYID", "SOTTO_NOTARY_ISSUER": "ISSUER",
            ]
        )
        XCTAssertEqual(result.status, 0, result.output)
        let log = try String(contentsOf: stubs.log, encoding: .utf8)
        XCTAssertTrue(log.contains("xcrun notarytool submit"), log)
        XCTAssertTrue(log.contains("xcrun stapler staple"), log)
        XCTAssertTrue(log.contains("spctl --assess"), log)
        XCTAssertTrue(log.contains("--options runtime"), "hardened runtime on a distribution build")
    }

    func testTheSignPhaseSourceRunsNoDependencyTool() throws {
        let body = try functionBody("sign_phase")
        for tool in ["swift ", "cargo ", "uv ", "pip ", "python", "gradle", "npm ", "npx "] {
            XCTAssertFalse(body.contains(tool), "sign_phase invokes \(tool)")
        }
        XCTAssertFalse(body.contains("sotto-package"), "the Swift packager is build-side")
    }

    // MARK: no mode

    func testNoModeBuildsThenSignsWithTheBuildStrippedOfSigningEnvironment() throws {
        let stubs = try makeBuildStubs()
        let sign = try makeSignStubs()
        // One PATH holding both stub sets: swift, cargo, uv succeed; codesign and friends log.
        let merged = root.appendingPathComponent("merged")
        try files.createDirectory(at: merged, withIntermediateDirectories: true)
        for name in ["swift", "cargo", "uv"] {
            try files.copyItem(
                at: stubs.path.appendingPathComponent(name), to: merged.appendingPathComponent(name)
            )
        }
        for name in ["codesign", "hdiutil", "xcrun", "spctl"] {
            try files.copyItem(
                at: sign.path.appendingPathComponent(name), to: merged.appendingPathComponent(name)
            )
        }
        let envProbe = merged.appendingPathComponent("uv")
        try write(
            "#!/bin/bash\necho \"identity=[${SOTTO_CODESIGN_IDENTITY:-}]\" >> \"\(root.path)/uv-env.log\"\necho v1\n",
            to: envProbe, executable: true
        )
        var environment = stubs.environment
        environment["SOTTO_CODESIGN_IDENTITY"] = "-"
        let result = try run([], path: merged, environment: environment)
        XCTAssertEqual(result.status, 0, result.output)
        let probe = try String(contentsOf: root.appendingPathComponent("uv-env.log"), encoding: .utf8)
        XCTAssertTrue(probe.contains("identity=[]"), "build ran with signing variables stripped: \(probe)")
        XCTAssertTrue(files.fileExists(atPath: root.appendingPathComponent("dist/Sotto-9.9.9.dmg").path))
        XCTAssertTrue(files.fileExists(atPath: unsignedDir.appendingPathComponent("Sotto-unsigned.tar").path))
    }

    func testAnUnknownModeIsRefused() throws {
        let stubs = try makeSignStubs()
        let result = try run(["frobnicate"], path: stubs.path)
        XCTAssertNotEqual(result.status, 0)
        XCTAssertTrue(result.output.contains("usage"), result.output)
    }
}
