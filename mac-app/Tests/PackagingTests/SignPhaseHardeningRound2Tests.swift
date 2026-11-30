// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import Foundation
import XCTest

/// More sign phase hardening: PATH before sanitizing, newline names, the backstops, the test seam.
extension SignPhaseHardeningTests {
    func testNoExternalCommandRunsThroughThePathBeforeTheEnvironmentIsFixed() throws {
        let stubs = try makeSignStubs()
        let input = try makeUnsignedTar()
        let poison = root.appendingPathComponent("poison-all")
        var names = Set<String>()
        for dir in ["/usr/bin", "/bin", "/usr/sbin", "/sbin"] {
            names.formUnion((try? files.contentsOfDirectory(atPath: dir)) ?? [])
        }
        try makeFailingStubs(names.sorted(), in: poison)
        let result = try run(
            ["sign", "--input", input.tar.path, "--sha256", input.sha], path: stubs.path,
            environment: [
                "PATH": "\(poison.path):\(stubs.path.path):/usr/bin:/bin",
                "SOTTO_SIGN_P12_PASSWORD": "visible-to-a-hostile-dirname",
            ]
        )
        XCTAssertEqual(result.status, 0, result.output)
        XCTAssertEqual(forbiddenLog, "", "a command ran through the caller's PATH")
    }

    func testAnEntryNameWithANewlineIsRefused() throws {
        let result = try signHostile([["name": "Sotto.app/Contents/Resources/m\n-x", "content": "x"]])
        assertRefusedBeforeSigning(result, message: "control character")
    }

    /// A `tar` whose listings hide one entry, so only the checks after extraction can catch it.
    func signWithHiddenEntry(_ entry: [String: String]) throws -> SignResult {
        let stubs = try makeSignStubs()
        try write(
            "#!/bin/bash\ncase \"$1\" in\n-tf | -tvf) /usr/bin/tar \"$@\" | /usr/bin/grep -v hidden-entry ;;\n"
                + "*) exec /usr/bin/tar \"$@\" ;;\nesac\n",
            to: stubs.path.appendingPathComponent("tar"), executable: true
        )
        let base = try makeUnsignedTar()
        let hostile = root.appendingPathComponent("in/hostile.tar")
        try craftTar(base: base.tar, extra: [entry], to: hostile)
        let result = try run(["sign", "--input", hostile.path, "--sha256", sha256(of: hostile)], path: stubs.path)
        return SignResult(status: result.status, output: result.output, stubs: stubs)
    }

    func testTheBackstopCatchesASymlinkTheListingHid() throws {
        let result = try signWithHiddenEntry([
            "name": "Sotto.app/Contents/hidden-entry", "kind": "symlink", "target": "/etc/hosts",
        ])
        assertRefusedBeforeSigning(result, message: "unpacked as a link or special file")
    }

    func testTheBackstopCatchesAHardLinkTheListingHid() throws {
        let result = try signWithHiddenEntry([
            "name": "Sotto.app/Contents/hidden-entry", "kind": "hardlink", "target": "Sotto.app/Contents/Info.plist",
        ])
        assertRefusedBeforeSigning(result, message: "hard link")
    }

    func testTheTestToolSeamIsRefusedWithARealIdentityOrNotaryCredentials() throws {
        let key = root.appendingPathComponent("AuthKey.p8")
        try write("not a key", to: key)
        let cases: [[String: String]] = [
            ["SOTTO_CODESIGN_IDENTITY": "Developer ID Application: Real (ABCDE12345)"],
            ["SOTTO_NOTARY_KEY": key.path, "SOTTO_NOTARY_KEY_ID": "K", "SOTTO_NOTARY_ISSUER": "I"],
        ]
        for environment in cases {
            let stubs = try makeSignStubs()
            let input = try makeUnsignedTar()
            let result = try run(
                ["sign", "--input", input.tar.path, "--sha256", input.sha], path: stubs.path,
                environment: environment
            )
            XCTAssertNotEqual(result.status, 0, result.output)
            XCTAssertTrue(result.output.contains("SOTTO_TEST_TOOL_DIR"), result.output)
            XCTAssertFalse(files.fileExists(atPath: stubs.log.path), "a signing tool ran")
            for name in ["sign-stubs", "in", "staging"] {
                try? files.removeItem(at: root.appendingPathComponent(name))
            }
        }
    }

    func testATestIdentityRefusesNotaryCredentialsOutsideTheToolFolder() throws {
        let stubs = try makeSignStubs()
        let input = try makeUnsignedTar()
        let key = root.appendingPathComponent("AuthKey.p8")
        try write("not a key", to: key)
        let result = try run(
            ["sign", "--input", input.tar.path, "--sha256", input.sha], path: stubs.path,
            environment: [
                "SOTTO_CODESIGN_IDENTITY": "Sotto Test Identity: Test (ABCDE12345)",
                "SOTTO_NOTARY_KEY": key.path, "SOTTO_NOTARY_KEY_ID": "K", "SOTTO_NOTARY_ISSUER": "I",
            ]
        )
        XCTAssertNotEqual(result.status, 0, result.output)
        XCTAssertTrue(result.output.contains("SOTTO_TEST_TOOL_DIR"), result.output)
        XCTAssertFalse(files.fileExists(atPath: stubs.log.path), "a signing tool ran")
    }

    func testTheNoModeBuildChildIsLaunchedByAbsolutePath() throws {
        let text = try String(contentsOf: packageSh, encoding: .utf8)
        XCTAssertTrue(text.contains("script_path=\"$mac_app_dir/scripts/${script_path##*/}\""), "relative script_path")
    }

    func testImportedUnsetAndCompgenFunctionsAreNotRunByThePurge() throws {
        let stubs = try makeSignStubs()
        let input = try makeUnsignedTar()
        let log = root.appendingPathComponent("forbidden.log").path
        let result = try run(
            ["sign", "--input", input.tar.path, "--sha256", input.sha], path: stubs.path,
            environment: [
                "BASH_FUNC_unset%%": "() { echo unset >> \(log); builtin unset \"$@\"; }",
                "BASH_FUNC_compgen%%": "() { echo compgen >> \(log); builtin compgen \"$@\"; }",
            ]
        )
        XCTAssertEqual(result.status, 0, result.output)
        XCTAssertEqual(forbiddenLog, "", "an imported function ran during the purge")
    }

    func testAVersionThatIsNotPlainDigitsIsRefused() throws {
        let hostile = plist.replacingOccurrences(of: "9.9.9", with: "1.0.0/../evil")
        let result = try signHostile([["name": "Sotto.app/Contents/Info.plist", "content": hostile]])
        assertRefusedBeforeSigning(result, message: "version")
    }
}
