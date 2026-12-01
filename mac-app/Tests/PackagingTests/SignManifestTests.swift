// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import Foundation
import XCTest

/// The `--manifest` cross-check of `package.sh sign`.
final class SignManifestTests: PackagingScriptTestCase {
    func goodManifest(for tar: (tar: URL, sha: String)) throws -> [String] {
        let files = [
            "Sotto.app/Contents/MacOS/SottoMenuBar", "Sotto.app/Contents/MacOS/sotto-sidecar",
            "Sotto.app/Contents/Resources/sotto-orchestrator/sotto-orchestrator",
            "Sotto.app/Contents/Resources/sotto-orchestrator/_internal/libpython.dylib",
        ]
        let any = try sha256(of: URL(fileURLWithPath: "/usr/bin/true"))
        return ["\(tar.sha)  Sotto-unsigned.tar"] + files.map { "macho \(any) \($0)" }
    }

    func signWithManifest(_ lines: (String) throws -> [String]) throws -> SignResult {
        let stubs = try makeSignStubs()
        let input = try makeUnsignedTar()
        let manifest = root.appendingPathComponent("in/manifest.txt")
        try write(lines(input.sha).joined(separator: "\n") + "\n", to: manifest)
        let result = try run(
            ["sign", "--input", input.tar.path, "--sha256", input.sha, "--manifest", manifest.path], path: stubs.path
        )
        return SignResult(status: result.status, output: result.output, stubs: stubs)
    }

    func testAMatchingManifestIsAccepted() throws {
        let result = try signWithManifest { try self.goodManifest(for: (URL(fileURLWithPath: "/x"), $0)) }
        XCTAssertEqual(result.status, 0, result.output)
    }

    func testAManifestWhoseMachOHashDoesNotMatchIsRefused() throws {
        let result = try signWithManifest { sha in
            var lines = try self.goodManifest(for: (URL(fileURLWithPath: "/x"), sha))
            lines[1] = "macho \(String(repeating: "0", count: 64)) Sotto.app/Contents/MacOS/SottoMenuBar"
            return lines
        }
        assertRefusedBeforeSigning(result, message: "manifest hash mismatch")
    }

    func testAManifestThatOmitsAMachOIsRefused() throws {
        let result = try signWithManifest { sha in
            try Array(self.goodManifest(for: (URL(fileURLWithPath: "/x"), sha)).dropLast())
        }
        assertRefusedBeforeSigning(result, message: "not listed in the manifest")
    }

    func testAManifestWhoseFirstLineIsNotTheTarHashIsRefused() throws {
        let result = try signWithManifest { sha in
            var lines = try self.goodManifest(for: (URL(fileURLWithPath: "/x"), sha))
            lines[0] = "\(String(repeating: "1", count: 64))  Sotto-unsigned.tar"
            return lines
        }
        assertRefusedBeforeSigning(result, message: "does not start with the verified tar hash")
    }

    func testAManifestPathThatClimbsOutIsRefused() throws {
        let result = try signWithManifest { sha in
            try self.goodManifest(for: (URL(fileURLWithPath: "/x"), sha)) + ["macho \(sha) ../../etc/hosts"]
        }
        assertRefusedBeforeSigning(result, message: "refusing manifest path")
    }

    func testRelativeInputAndManifestPathsResolveAgainstTheCallersDirectory() throws {
        let stubs = try makeSignStubs()
        let input = try makeUnsignedTar()
        let manifest = root.appendingPathComponent("in/manifest.txt")
        try write(
            goodManifest(for: (input.tar, input.sha)).joined(separator: "\n") + "\n", to: manifest
        )
        let result = try run(
            ["sign", "--input", "in/Sotto-unsigned.tar", "--sha256", input.sha, "--manifest", "in/manifest.txt"],
            path: stubs.path
        )
        XCTAssertEqual(result.status, 0, result.output)
    }
}
