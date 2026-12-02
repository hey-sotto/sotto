// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

import Foundation
import XCTest

/// The sign phase treats the tar, its manifest, PATH and the environment as hostile.
final class SignPhaseHardeningTests: PackagingScriptTestCase {
    // MARK: build phase refuses signing material (review item 7)

    func testTheBuildPhaseRefusesAnyInheritedSigningVariable() throws {
        let stubs = try makeBuildStubs()
        for name in [
            "SOTTO_CODESIGN_IDENTITY", "SOTTO_NOTARY_KEY", "SOTTO_NOTARY_KEY_ID", "SOTTO_SIGN_P12_PASSWORD",
            "SOTTO_ANDROID_KEYSTORE", "SOTTO_ANDROID_KEY_PASS_FILE", "SOTTO_RELEASE_ENV", "SIGN_KEYCHAIN",
        ] {
            var environment = stubs.environment
            environment[name] = "hunter2"
            let result = try run(["build"], path: stubs.path, environment: environment)
            XCTAssertNotEqual(result.status, 0, "\(name) must stop the build: \(result.output)")
            XCTAssertTrue(result.output.contains(name), "the refusal names \(name): \(result.output)")
            XCTAssertFalse(files.fileExists(atPath: unsignedDir.path), "\(name): nothing was built")
            try? files.removeItem(at: root.appendingPathComponent("dist"))
        }
    }

    func testTheBuildPhaseRefusesASymlinkInTheStagedApp() throws {
        let stubs = try makeBuildStubs()
        let orchestrator = root.appendingPathComponent("prebuilt/sotto-orchestrator")
        try files.createSymbolicLink(
            atPath: orchestrator.appendingPathComponent("_internal/link").path, withDestinationPath: "/etc/hosts"
        )
        let result = try run(["build"], path: stubs.path, environment: stubs.environment)
        XCTAssertNotEqual(result.status, 0, result.output)
        XCTAssertTrue(result.output.contains("symlink") || result.output.contains("non-regular"), result.output)
    }

    // MARK: sign phase hostile archives (review items 1, 8, 11)

    func craftTar(base: URL, extra: [[String: String]], to output: URL) throws {
        let script = """
        import json, sys, tarfile, io
        base, out, spec = sys.argv[1], sys.argv[2], json.loads(sys.argv[3])
        with tarfile.open(base) as src, tarfile.open(out, "w", format=tarfile.GNU_FORMAT) as dst:
            for m in src.getmembers():
                f = src.extractfile(m) if m.isfile() else None
                dst.addfile(m, f)
            for e in spec:
                info = tarfile.TarInfo(e["name"])
                kind = e.get("kind", "file")
                info.mode = int(e.get("mode", "493"))
                if kind == "symlink":
                    info.type = tarfile.SYMTYPE; info.linkname = e["target"]; dst.addfile(info)
                elif kind == "hardlink":
                    info.type = tarfile.LNKTYPE; info.linkname = e["target"]; dst.addfile(info)
                elif kind == "fifo":
                    info.type = tarfile.FIFOTYPE; dst.addfile(info)
                else:
                    data = e.get("content", "x").encode()
                    info.size = len(data); dst.addfile(info, io.BytesIO(data))
        """
        let scriptURL = root.appendingPathComponent("craft.py")
        try write(script, to: scriptURL)
        try files.createDirectory(at: output.deletingLastPathComponent(), withIntermediateDirectories: true)
        let spec = try String(data: JSONSerialization.data(withJSONObject: extra), encoding: .utf8) ?? "[]"
        let out = try shell("/usr/bin/python3", ["-I", scriptURL.path, base.path, output.path, spec])
        XCTAssertTrue(files.fileExists(atPath: output.path), out)
    }

    func signHostile(
        _ extra: [[String: String]], manifest: String? = nil
    ) throws -> SignResult {
        let stubs = try makeSignStubs()
        let base = try makeUnsignedTar()
        let hostile = root.appendingPathComponent("in/hostile.tar")
        try craftTar(base: base.tar, extra: extra, to: hostile)
        var arguments = try ["sign", "--input", hostile.path, "--sha256", sha256(of: hostile)]
        if let manifest {
            let file = root.appendingPathComponent("in/manifest.txt")
            try write(manifest, to: file)
            arguments += ["--manifest", file.path]
        }
        let result = try run(arguments, path: stubs.path)
        return SignResult(status: result.status, output: result.output, stubs: stubs)
    }

    func testASymlinkInTheArchiveIsRefusedAndNothingOutsideIsSigned() throws {
        let outside = root.appendingPathComponent("outside-payload")
        try copyBinary(to: outside)
        let result = try signHostile([[
            "name": "Sotto.app/Contents/MacOS/sotto-extra", "kind": "symlink", "target": outside.path,
        ]])
        assertRefusedBeforeSigning(result, message: "refusing archive entry")
        XCTAssertFalse(
            ((try? String(contentsOf: root.appendingPathComponent("signed.list"), encoding: .utf8)) ?? "")
                .contains(outside.path)
        )
    }

    func testASymlinkedSidecarOrAppIsRefused() throws {
        for name in ["Sotto.app/Contents/MacOS/sotto-sidecar", "Other.app"] {
            try? files.removeItem(at: root.appendingPathComponent("in"))
            try? files.removeItem(at: root.appendingPathComponent("staging"))
            try? files.removeItem(at: root.appendingPathComponent("sign-stubs"))
            let result = try signHostile([["name": name, "kind": "symlink", "target": "/Users/Shared/Evil"]])
            assertRefusedBeforeSigning(result, message: "refusing archive entry")
        }
    }

    func testAnAbsoluteEntryIsRefusedWithTheScriptsOwnMessage() throws {
        let result = try signHostile([["name": "/tmp/sotto-absolute-entry", "content": "x"]])
        assertRefusedBeforeSigning(result, message: "refusing archive entry")
    }

    func testAParentDirectoryEntryIsRefusedWithTheScriptsOwnMessage() throws {
        let result = try signHostile([["name": "Sotto.app/../escape", "content": "x"]])
        assertRefusedBeforeSigning(result, message: "refusing archive entry")
    }

    func testAHardLinkAndASpecialFileAreRefused() throws {
        let hard = try signHostile([[
            "name": "Sotto.app/Contents/hard", "kind": "hardlink", "target": "Sotto.app/Contents/Info.plist",
        ]])
        assertRefusedBeforeSigning(hard, message: "refusing archive entry")
        try? files.removeItem(at: root.appendingPathComponent("in"))
        try? files.removeItem(at: root.appendingPathComponent("staging"))
        try? files.removeItem(at: root.appendingPathComponent("sign-stubs"))
        let fifo = try signHostile([["name": "Sotto.app/Contents/pipe", "kind": "fifo"]])
        assertRefusedBeforeSigning(fifo, message: "refusing archive entry")
    }

    func testASetuidFileIsRefused() throws {
        let result = try signHostile([["name": "Sotto.app/Contents/MacOS/suid", "mode": "2541", "content": "x"]])
        assertRefusedBeforeSigning(result, message: "refusing archive entry")
    }

    func testTheExtractionDropsArchiveMetadata() throws {
        let text = try String(contentsOf: packageSh, encoding: .utf8)
        for flag in ["--no-xattrs", "--no-acls", "--no-fflags", "--no-mac-metadata", "--no-same-owner"] {
            XCTAssertTrue(text.contains(flag), "tar extraction lacks \(flag)")
        }
    }

    // MARK: sign phase trust (review items 2, 5, 12)

    func testAPoisonedPathDirectoryIsNeverRunBySignPhase() throws {
        let stubs = try makeSignStubs()
        let input = try makeUnsignedTar()
        let poison = root.appendingPathComponent("poison")
        try makeFailingStubs(
            ["shasum", "tar", "file", "plutil", "find", "cut", "sort", "mv", "rm", "mktemp", "cp", "ditto"],
            in: poison
        )
        let process = try run(
            ["sign", "--input", input.tar.path, "--sha256", input.sha], path: stubs.path,
            environment: ["PATH": "\(poison.path):\(stubs.path.path):/usr/bin:/bin"]
        )
        XCTAssertEqual(process.status, 0, process.output)
        XCTAssertEqual(forbiddenLog, "", "the sign phase ran a tool found through PATH")
    }

    func testAnExportedShellFunctionCannotShadowATool() throws {
        let stubs = try makeSignStubs()
        let input = try makeUnsignedTar()
        let result = try run(
            ["sign", "--input", input.tar.path, "--sha256", input.sha], path: stubs.path,
            environment: ["BASH_FUNC_shasum%%": "() { echo poisoned >> \(root.path)/forbidden.log; /usr/bin/false; }"]
        )
        XCTAssertEqual(result.status, 0, result.output)
        XCTAssertEqual(forbiddenLog, "")
    }

    func testTheSignPhaseClearsTheEnvironmentItDoesNotNeed() throws {
        let stubs = try makeSignStubs()
        let real = stubs.path.appendingPathComponent("codesign")
        let renamed = stubs.path.appendingPathComponent("codesign-real")
        try files.moveItem(at: real, to: renamed)
        try write(
            "#!/bin/bash\nenv >> \"\(root.path)/codesign-env.log\"\nexec \"\(renamed.path)\" \"$@\"\n",
            to: real, executable: true
        )
        let input = try makeUnsignedTar()
        // DYLD_INSERT_LIBRARIES points at a file that does not exist. With SIP on, dyld ignores it for
        // /bin/bash. GitHub-hosted macOS runners run with SIP off, where dyld would abort the first
        // process before the script runs, so the variable is only sent where SIP is on. The variable
        // that is always sent, DYLD_LIBRARY_PATH, is harmless to load and must still be cleared.
        var leakedEnvironment = [
            "BUILD_USER_TOKEN": "leak-me", "SOTTO_ANDROID_KEYSTORE_PASS_FILE": "/x",
            "DYLD_LIBRARY_PATH": "/x", "DYLD_FALLBACK_LIBRARY_PATH": "/x", "SOTTO_CODESIGN_IDENTITY": "-",
        ]
        if systemIntegrityProtectionIsOn() {
            leakedEnvironment["DYLD_INSERT_LIBRARIES"] = "/x"
        }
        let result = try run(
            ["sign", "--input", input.tar.path, "--sha256", input.sha], path: stubs.path,
            environment: leakedEnvironment
        )
        XCTAssertEqual(result.status, 0, result.output)
        let env = try String(contentsOf: root.appendingPathComponent("codesign-env.log"), encoding: .utf8)
        XCTAssertFalse(env.contains("BUILD_USER_TOKEN"), env)
        XCTAssertFalse(env.contains("SOTTO_ANDROID_KEYSTORE_PASS_FILE"), env)
        XCTAssertFalse(env.contains("DYLD_"), env)
        XCTAssertTrue(
            env.contains("PATH=\(stubs.path.path):/usr/bin:/bin:/usr/sbin:/sbin\n"), "a fixed PATH: \(env)"
        )
    }

    func testTheInputIsCopiedBeforeItIsHashedAndOnlyTheCopyIsUsed() throws {
        let stubs = try makeSignStubs()
        let input = try makeUnsignedTar()
        let evil = root.appendingPathComponent("evil.tar")
        try craftTar(base: input.tar, extra: [["name": "Sotto.app/Contents/evil-marker", "content": "evil"]], to: evil)
        // A shasum that swaps the original input for the evil tar right after it hashes.
        try write(
            "#!/bin/bash\n/usr/bin/shasum \"$@\"\ncp \"\(evil.path)\" \"\(input.tar.path)\"\n",
            to: stubs.path.appendingPathComponent("shasum"), executable: true
        )
        let result = try run(["sign", "--input", input.tar.path, "--sha256", input.sha], path: stubs.path)
        XCTAssertEqual(result.status, 0, result.output)
        XCTAssertFalse(
            files.fileExists(atPath: root.appendingPathComponent("dist/Sotto.app/Contents/evil-marker").path),
            "bytes swapped in after the hash were signed"
        )
        XCTAssertTrue(
            files.fileExists(atPath: root.appendingPathComponent("dist/Sotto.app/Contents/Info.plist").path)
        )
    }

    func testNoModeStripsEverySigningVariableFromTheBuild() throws {
        let stubs = try makeBuildStubs()
        let sign = try makeSignStubs()
        let merged = root.appendingPathComponent("merged")
        try files.createDirectory(at: merged, withIntermediateDirectories: true)
        for name in ["swift", "cargo"] {
            try files.copyItem(at: stubs.path.appendingPathComponent(name), to: merged.appendingPathComponent(name))
        }
        for name in ["codesign", "hdiutil", "xcrun", "spctl"] {
            try files.copyItem(at: sign.path.appendingPathComponent(name), to: merged.appendingPathComponent(name))
        }
        try write(
            "#!/bin/bash\nenv | grep -E 'SOTTO_(CODESIGN|NOTARY|SIGN|ANDROID_KEY|RELEASE_ENV)|SIGN_KEYCHAIN'"
                + " >> \"\(root.path)/uv-env.log\"\necho v1\n",
            to: merged.appendingPathComponent("uv"), executable: true
        )
        var environment = stubs.environment
        environment["SOTTO_ANDROID_KEYSTORE"] = "/k"
        environment["SOTTO_ANDROID_KEY_ALIAS"] = "a"
        environment["SOTTO_RELEASE_ENV"] = "/r"
        environment["SIGN_KEYCHAIN"] = "kc"
        environment["SOTTO_SIGN_P12_PASSWORD"] = "pw"
        let result = try run([], path: merged, environment: environment)
        XCTAssertEqual(result.status, 0, result.output)
        let probe = (try? String(contentsOf: root.appendingPathComponent("uv-env.log"), encoding: .utf8)) ?? ""
        XCTAssertEqual(probe, "", "the build saw signing variables: \(probe)")
    }

    func testTheSignPhaseSourceReachesSigningToolsByAbsoluteSystemPath() throws {
        let text = try String(contentsOf: packageSh, encoding: .utf8)
        XCTAssertTrue(text.hasPrefix("#!/bin/bash\n"), "the shebang must not search PATH")
        for tool in ["codesign", "hdiutil", "xcrun", "shasum", "tar", "ditto"] {
            XCTAssertTrue(text.contains("/usr/bin/\(tool)") || text.contains("sys_tool \(tool)"), "\(tool)")
        }
        let body = try functionBody("sign_phase")
        for bare in ["\ncodesign ", "\nhdiutil ", "\nxcrun ", "\nditto ", "\nspctl "] {
            let name = bare.trimmingCharacters(in: .whitespacesAndNewlines)
            XCTAssertFalse(("\n" + body).contains(bare), "sign_phase runs \(name) by name")
        }
    }

    private func systemIntegrityProtectionIsOn() -> Bool {
        guard let status = try? shell("/usr/bin/csrutil", ["status"]) else { return false }
        return status.contains("enabled") && !status.contains("disabled")
    }
}
