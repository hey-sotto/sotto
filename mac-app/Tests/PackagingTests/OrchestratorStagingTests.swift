// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

import Foundation
import XCTest

/// Drives `scripts/stage-orchestrator.sh`, the step `package.sh` runs to stage and sign the
/// bundled orchestrator, against a fake PyInstaller onedir folder. Signing is ad-hoc (or a
/// logging stub), never a real identity.
final class OrchestratorStagingTests: XCTestCase {
    private var root: URL!
    private let files = FileManager.default

    private var scripts: URL {
        URL(fileURLWithPath: #filePath)
            .deletingLastPathComponent() // PackagingTests
            .deletingLastPathComponent() // Tests
            .deletingLastPathComponent() // mac-app
            .appendingPathComponent("scripts")
    }

    private var entitlements: URL {
        scripts.deletingLastPathComponent().appendingPathComponent("Signing/orchestrator.entitlements")
    }

    override func setUpWithError() throws {
        root = files.temporaryDirectory.appendingPathComponent("stage-orch-\(UUID().uuidString)")
        try files.createDirectory(at: root, withIntermediateDirectories: true)
    }

    override func tearDownWithError() throws {
        try? files.removeItem(at: root)
    }

    /// A onedir-shaped folder: the executable, a dylib and an extension module nested at
    /// different depths, and a data file. The Mach-O files are copies of a system binary.
    private func makeFolderBuild() throws -> URL {
        let folder = root.appendingPathComponent("build/sotto-orchestrator")
        let internalDir = folder.appendingPathComponent("_internal")
        let deep = internalDir.appendingPathComponent("pkg/sub")
        try files.createDirectory(at: deep, withIntermediateDirectories: true)
        for url in [
            folder.appendingPathComponent("sotto-orchestrator"),
            internalDir.appendingPathComponent("libpython.dylib"),
            deep.appendingPathComponent("ext.so"),
        ] {
            try files.copyItem(at: URL(fileURLWithPath: "/usr/bin/true"), to: url)
        }
        try Data("{}".utf8).write(to: internalDir.appendingPathComponent("data.json"))
        return folder
    }

    /// A codesign stand-in. Signing calls are logged to `log` and remembered; `--verify` and
    /// `-d` answer from what was remembered, the way the real tool answers from the file. A file
    /// whose name matches `STUB_SKIP` is never remembered, so it reads as unsigned.
    /// `STUB_NORUNTIME` and `STUB_NOTIMESTAMP` drop the runtime flag or the timestamp line for a
    /// matching file.
    private func makeCodesignStub(log: URL) throws -> URL {
        let stub = root.appendingPathComponent("codesign-stub.sh")
        let signed = root.appendingPathComponent("signed.list")
        let script = """
        #!/bin/bash
        signed="\(signed.path)"
        touch "$signed"
        case "$1" in
        --verify) grep -qxF "${@: -1}" "$signed"; exit $? ;;
        -d*)
            file="${@: -1}"
            if grep -qxF "$file" "$signed"; then
                if [[ -n "${STUB_NORUNTIME:-}" && "$file" == *"$STUB_NORUNTIME" ]]; then
                    echo "flags=0x2(adhoc)" >&2
                else
                    echo "flags=0x10000(runtime)" >&2
                fi
                echo "Authority=Developer ID Application: Test" >&2
                if [[ -z "${STUB_NOTIMESTAMP:-}" || "$file" != *"$STUB_NOTIMESTAMP" ]]; then
                    echo "Timestamp=Nov 29, 2026 at 12:00:00" >&2
                fi
                exit 0
            fi
            echo "$file: code object is not signed at all" >&2
            exit 1 ;;
        esac
        echo "$*" >> "\(log.path)"
        file="${@: -1}"
        if [[ -n "${STUB_SKIP:-}" && "$file" == *"$STUB_SKIP" ]]; then exit 0; fi
        echo "$file" >> "$signed"

        """
        try Data(script.utf8).write(to: stub)
        try files.setAttributes([.posixPermissions: 0o755], ofItemAtPath: stub.path)
        return stub
    }

    @discardableResult
    private func stage(
        source: URL, contents: URL, environment: [String: String] = [:]
    ) throws -> (status: Int32, output: String) {
        let process = Process()
        let pipe = Pipe()
        process.executableURL = URL(fileURLWithPath: "/bin/bash")
        process.arguments = [
            scripts.appendingPathComponent("stage-orchestrator.sh").path,
            source.path, contents.path, entitlements.path,
        ]
        process.environment = ["PATH": "/usr/bin:/bin"].merging(environment) { _, new in new }
        process.standardOutput = pipe
        process.standardError = pipe
        try process.run()
        let data = pipe.fileHandleForReading.readDataToEndOfFile()
        process.waitUntilExit()
        return (process.terminationStatus, String(bytes: data, encoding: .utf8) ?? "")
    }

    func testAFolderBuildIsStagedWholeUnderResources() throws {
        let contents = root.appendingPathComponent("sotto.app/Contents")
        let result = try stage(source: makeFolderBuild(), contents: contents)
        XCTAssertEqual(result.status, 0, result.output)
        let helper = contents.appendingPathComponent("Resources/sotto-orchestrator")
        XCTAssertTrue(files.isExecutableFile(atPath: helper.appendingPathComponent("sotto-orchestrator").path))
        XCTAssertTrue(files.fileExists(atPath: helper.appendingPathComponent("_internal/libpython.dylib").path))
        XCTAssertTrue(files.fileExists(atPath: helper.appendingPathComponent("_internal/pkg/sub/ext.so").path))
        XCTAssertTrue(files.fileExists(atPath: helper.appendingPathComponent("_internal/data.json").path))
        XCTAssertFalse(files.fileExists(atPath: contents.appendingPathComponent("MacOS/sotto-orchestrator").path))
        XCTAssertTrue(result.output.contains("folder build"), "the output says which source it staged")
    }

    func testTheRecognizerFolderIsStagedAndSignedUnderItsOwnName() throws {
        let folder = root.appendingPathComponent("build/sotto-recognizer")
        let internalDir = folder.appendingPathComponent("_internal")
        try files.createDirectory(at: internalDir, withIntermediateDirectories: true)
        let machOs = [
            folder.appendingPathComponent("sotto-recognizer"),
            internalDir.appendingPathComponent("libopus.0.dylib"),
        ]
        for url in machOs {
            try files.copyItem(at: URL(fileURLWithPath: "/usr/bin/true"), to: url)
        }
        let log = root.appendingPathComponent("codesign.log")
        let stub = try makeCodesignStub(log: log)
        let contents = root.appendingPathComponent("sotto.app/Contents")
        let result = try stage(
            source: folder, contents: contents,
            environment: ["SOTTO_STAGE_NAME": "sotto-recognizer", "SOTTO_TEST_CODESIGN": stub.path]
        )
        XCTAssertEqual(result.status, 0, result.output)
        let staged = contents.appendingPathComponent("Resources/sotto-recognizer")
        XCTAssertTrue(files.isExecutableFile(atPath: staged.appendingPathComponent("sotto-recognizer").path))
        XCTAssertTrue(files.fileExists(atPath: staged.appendingPathComponent("_internal/libopus.0.dylib").path))
        let lines = try String(contentsOf: log, encoding: .utf8).split(separator: "\n").map(String.init)
        XCTAssertTrue(lines.last?.hasSuffix("Resources/sotto-recognizer/sotto-recognizer") == true, "\(lines)")
    }

    func testASingleBinaryOverrideKeepsTheMacOSLocation() throws {
        let binary = root.appendingPathComponent("prebuilt-orchestrator")
        try files.copyItem(at: URL(fileURLWithPath: "/usr/bin/true"), to: binary)
        let contents = root.appendingPathComponent("sotto.app/Contents")
        let result = try stage(source: binary, contents: contents)
        XCTAssertEqual(result.status, 0, result.output)
        XCTAssertTrue(files.isExecutableFile(atPath: contents.appendingPathComponent("MacOS/sotto-orchestrator").path))
        XCTAssertFalse(files.fileExists(atPath: contents.appendingPathComponent("Resources").path))
        XCTAssertTrue(result.output.contains("single binary"), "the output says which source it staged")
    }

    func testAFolderWithoutTheExecutableFailsLoudly() throws {
        let empty = root.appendingPathComponent("empty")
        try files.createDirectory(at: empty, withIntermediateDirectories: true)
        let result = try stage(source: empty, contents: root.appendingPathComponent("Contents"))
        XCTAssertNotEqual(result.status, 0)
        XCTAssertTrue(result.output.contains("sotto-orchestrator"))
    }

    func testSigningRunsInsideOutWithTheEntitlementsOnTheMainExecutableOnly() throws {
        let log = root.appendingPathComponent("codesign.log")
        let stub = try makeCodesignStub(log: log)

        let contents = root.appendingPathComponent("sotto.app/Contents")
        let result = try stage(
            source: makeFolderBuild(), contents: contents,
            environment: ["SOTTO_TEST_CODESIGN": stub.path, "SOTTO_CODESIGN_IDENTITY": "Developer ID Application: Test"]
        )
        XCTAssertEqual(result.status, 0, result.output)

        let lines = try String(contentsOf: log, encoding: .utf8).split(separator: "\n").map(String.init)
        XCTAssertEqual(lines.count, 3, "every Mach-O is signed once: \(lines)")
        XCTAssertTrue(lines[0].hasSuffix("_internal/pkg/sub/ext.so"), "deepest first: \(lines)")
        XCTAssertTrue(lines[1].hasSuffix("_internal/libpython.dylib"), "\(lines)")
        XCTAssertTrue(lines[2].hasSuffix("Resources/sotto-orchestrator/sotto-orchestrator"), "main last: \(lines)")
        for line in lines {
            XCTAssertTrue(line.contains("--options runtime"), line)
            XCTAssertTrue(line.contains("--timestamp"), line)
            XCTAssertTrue(line.contains("--sign Developer ID Application: Test"), line)
        }
        XCTAssertFalse(lines[0].contains("--entitlements"))
        XCTAssertFalse(lines[1].contains("--entitlements"))
        XCTAssertTrue(lines[2].contains("--entitlements \(entitlements.path)"), lines[2])
    }

    func testAnAdHocSignatureVerifiesAndCarriesTheThreeEntitlements() throws {
        let contents = root.appendingPathComponent("sotto.app/Contents")
        let result = try stage(source: makeFolderBuild(), contents: contents)
        XCTAssertEqual(result.status, 0, result.output)
        let main = contents.appendingPathComponent("Resources/sotto-orchestrator/sotto-orchestrator").path
        let dylibPath = contents.appendingPathComponent("Resources/sotto-orchestrator/_internal/libpython.dylib").path
        for path in [main, dylibPath] {
            let verify = try run("/usr/bin/codesign", ["--verify", "--strict", path])
            XCTAssertEqual(verify.status, 0, verify.output)
        }
        let shown = try run("/usr/bin/codesign", ["-d", "--entitlements", "-", main])
        for key in [
            "com.apple.security.cs.allow-jit",
            "com.apple.security.cs.allow-unsigned-executable-memory",
            "com.apple.security.cs.disable-library-validation",
        ] {
            XCTAssertTrue(shown.output.contains(key), "missing \(key)")
        }
        let dylib = try run("/usr/bin/codesign", ["-d", "--entitlements", "-", dylibPath])
        XCTAssertFalse(dylib.output.contains("allow-jit"), "nothing but the main executable gets entitlements")
    }

    func testAMachOThatSigningLeftUnsignedFailsTheStage() throws {
        let log = root.appendingPathComponent("codesign.log")
        let stub = try makeCodesignStub(log: log)
        let result = try stage(
            source: makeFolderBuild(), contents: root.appendingPathComponent("sotto.app/Contents"),
            environment: ["SOTTO_TEST_CODESIGN": stub.path, "STUB_SKIP": "pkg/sub/ext.so"]
        )
        XCTAssertNotEqual(result.status, 0, "an unsigned Mach-O must not pass: \(result.output)")
        XCTAssertTrue(result.output.contains("ext.so"), "the failure names the file: \(result.output)")
    }

    func testAFullySignedFolderPassesTheVerificationStep() throws {
        let log = root.appendingPathComponent("codesign.log")
        let stub = try makeCodesignStub(log: log)
        let result = try stage(
            source: makeFolderBuild(), contents: root.appendingPathComponent("sotto.app/Contents"),
            environment: ["SOTTO_TEST_CODESIGN": stub.path, "SOTTO_CODESIGN_IDENTITY": "Developer ID Application: Test"]
        )
        XCTAssertEqual(result.status, 0, result.output)
    }

    func testAMachOWithoutTheHardenedRuntimeFlagFailsTheStage() throws {
        let stub = try makeCodesignStub(log: root.appendingPathComponent("codesign.log"))
        let result = try stage(
            source: makeFolderBuild(), contents: root.appendingPathComponent("sotto.app/Contents"),
            environment: ["SOTTO_TEST_CODESIGN": stub.path, "STUB_NORUNTIME": "libpython.dylib"]
        )
        XCTAssertNotEqual(result.status, 0, result.output)
        XCTAssertTrue(result.output.contains("hardened runtime"), result.output)
        XCTAssertTrue(result.output.contains("libpython.dylib"), "names the file: \(result.output)")
    }

    func testARealIdentityWithoutASecureTimestampFailsTheStage() throws {
        let stub = try makeCodesignStub(log: root.appendingPathComponent("codesign.log"))
        let result = try stage(
            source: makeFolderBuild(), contents: root.appendingPathComponent("sotto.app/Contents"),
            environment: [
                "SOTTO_TEST_CODESIGN": stub.path, "SOTTO_CODESIGN_IDENTITY": "Developer ID Application: Test",
                "STUB_NOTIMESTAMP": "pkg/sub/ext.so",
            ]
        )
        XCTAssertNotEqual(result.status, 0, result.output)
        XCTAssertTrue(result.output.contains("secure timestamp"), result.output)
        XCTAssertTrue(result.output.contains("ext.so"), "names the file: \(result.output)")
    }

    func testAMachOThatFileMisreportsStillFailsTheStage() throws {
        // A `file` stand-in that calls ext.so plain data. Detection by `file` alone would leave
        // that real Mach-O unsigned and unverified; the byte-magic pass must catch it.
        let bin = root.appendingPathComponent("bin")
        try files.createDirectory(at: bin, withIntermediateDirectories: true)
        let fileStub = bin.appendingPathComponent("file")
        let body = "#!/bin/bash\nif [[ \"${@: -1}\" == *ext.so ]]; then echo data; exit 0; fi\n"
            + "exec /usr/bin/file \"$@\"\n"
        try Data(body.utf8).write(to: fileStub)
        try files.setAttributes([.posixPermissions: 0o755], ofItemAtPath: fileStub.path)
        let stub = try makeCodesignStub(log: root.appendingPathComponent("codesign.log"))
        let result = try stage(
            source: makeFolderBuild(), contents: root.appendingPathComponent("sotto.app/Contents"),
            environment: ["SOTTO_TEST_CODESIGN": stub.path, "SOTTO_TEST_TOOL_DIR": bin.path]
        )
        XCTAssertNotEqual(result.status, 0, "a missed Mach-O must not pass: \(result.output)")
        XCTAssertTrue(result.output.contains("ext.so"), "names the file: \(result.output)")
    }

    func testAJavaClassFileIsNotMistakenForAMachO() throws {
        // A Java class file starts with the same cafebabe as a fat Mach-O, but its next four
        // bytes are the class version, not a small architecture count.
        let build = try makeFolderBuild()
        let header: [UInt8] = [0xCA, 0xFE, 0xBA, 0xBE, 0x00, 0x00, 0x00, 0x34, 0x00, 0x00]
        try Data(header).write(to: build.appendingPathComponent("_internal/Foo.class"))
        let stub = try makeCodesignStub(log: root.appendingPathComponent("codesign.log"))
        let result = try stage(
            source: build, contents: root.appendingPathComponent("sotto.app/Contents"),
            environment: ["SOTTO_TEST_CODESIGN": stub.path]
        )
        XCTAssertEqual(result.status, 0, "a class file must not fail the stage: \(result.output)")
    }

    func testTheLegacyCodesignVariableIsIgnored() throws {
        // A build step must not be able to swap the signing tool by setting CODESIGN.
        let ignoredLog = root.appendingPathComponent("ignored.log")
        let ignored = try makeCodesignStub(log: ignoredLog)
        let usedLog = root.appendingPathComponent("used.log")
        let used = try makeCodesignStub(log: usedLog)
        let result = try stage(
            source: makeFolderBuild(), contents: root.appendingPathComponent("sotto.app/Contents"),
            environment: ["CODESIGN": ignored.path, "SOTTO_TEST_CODESIGN": used.path]
        )
        XCTAssertEqual(result.status, 0, result.output)
        XCTAssertFalse(files.fileExists(atPath: ignoredLog.path), "CODESIGN was honored")
        XCTAssertTrue(files.fileExists(atPath: usedLog.path))
    }

    func testAFolderAlreadyStagedIsSignedInPlaceWithoutBeingCopied() throws {
        let contents = root.appendingPathComponent("sotto.app/Contents")
        let staged = contents.appendingPathComponent("Resources/sotto-orchestrator")
        try files.createDirectory(at: staged.deletingLastPathComponent(), withIntermediateDirectories: true)
        try files.copyItem(at: makeFolderBuild(), to: staged)
        let log = root.appendingPathComponent("codesign.log")
        let stub = try makeCodesignStub(log: log)
        let result = try stage(source: staged, contents: contents, environment: ["SOTTO_TEST_CODESIGN": stub.path])
        XCTAssertEqual(result.status, 0, result.output)
        XCTAssertTrue(files.fileExists(atPath: staged.appendingPathComponent("_internal/data.json").path))
        let calls = try String(contentsOf: log, encoding: .utf8).split(separator: "\n").map(String.init)
        XCTAssertEqual(calls.count, 3, "two nested Mach-O and the main executable: \(calls)")
        XCTAssertTrue(calls[2].contains("--entitlements"), calls[2])
    }

    func testASingleBinaryAlreadyStagedIsSignedInPlace() throws {
        let contents = root.appendingPathComponent("sotto.app/Contents")
        let main = contents.appendingPathComponent("MacOS/sotto-orchestrator")
        try files.createDirectory(at: main.deletingLastPathComponent(), withIntermediateDirectories: true)
        try files.copyItem(at: URL(fileURLWithPath: "/usr/bin/true"), to: main)
        let log = root.appendingPathComponent("codesign.log")
        let stub = try makeCodesignStub(log: log)
        let result = try stage(source: main, contents: contents, environment: ["SOTTO_TEST_CODESIGN": stub.path])
        XCTAssertEqual(result.status, 0, result.output)
        XCTAssertTrue(files.isExecutableFile(atPath: main.path))
        let calls = try String(contentsOf: log, encoding: .utf8).split(separator: "\n").map(String.init)
        XCTAssertEqual(calls.count, 1, "\(calls)")
    }

    func testAnExecutableFromInsideAFolderBuildIsRefusedAsASingleBinary() throws {
        let inner = try makeFolderBuild().appendingPathComponent("sotto-orchestrator")
        let contents = root.appendingPathComponent("sotto.app/Contents")
        let result = try stage(source: inner, contents: contents)
        XCTAssertNotEqual(result.status, 0, result.output)
        XCTAssertTrue(result.output.contains("_internal"), result.output)
        XCTAssertTrue(result.output.contains("folder"), "the message names the folder: \(result.output)")
        XCTAssertFalse(files.fileExists(atPath: contents.appendingPathComponent("MacOS/sotto-orchestrator").path))
    }
}

extension OrchestratorStagingTests {
    private func run(_ tool: String, _ arguments: [String]) throws -> (status: Int32, output: String) {
        let process = Process()
        let pipe = Pipe()
        process.executableURL = URL(fileURLWithPath: tool)
        process.arguments = arguments
        process.standardOutput = pipe
        process.standardError = pipe
        try process.run()
        let data = pipe.fileHandleForReading.readDataToEndOfFile()
        process.waitUntilExit()
        return (process.terminationStatus, String(bytes: data, encoding: .utf8) ?? "")
    }
}
