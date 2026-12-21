// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

import Foundation
import XCTest

struct SignStubs {
    let path: URL
    let log: URL
}

struct SignResult {
    let status: Int32
    let output: String
    let stubs: SignStubs
}

/// Shared fixtures for the `package.sh` script tests: stub tools, fake unsigned apps and tars.
class PackagingScriptTestCase: XCTestCase {
    var root: URL!
    let files = FileManager.default

    var macApp: URL {
        URL(fileURLWithPath: #filePath)
            .deletingLastPathComponent() // PackagingTests
            .deletingLastPathComponent() // Tests
            .deletingLastPathComponent() // mac-app
    }

    var packageSh: URL {
        macApp.appendingPathComponent("scripts/package.sh")
    }

    override func setUpWithError() throws {
        root = files.temporaryDirectory.appendingPathComponent("pkg-modes-\(UUID().uuidString)")
        try files.createDirectory(at: root, withIntermediateDirectories: true)
    }

    override func tearDownWithError() throws {
        try? files.removeItem(at: root)
    }

    // MARK: helpers

    func write(_ text: String, to url: URL, executable: Bool = false) throws {
        try files.createDirectory(at: url.deletingLastPathComponent(), withIntermediateDirectories: true)
        try Data(text.utf8).write(to: url)
        if executable {
            try files.setAttributes([.posixPermissions: 0o755], ofItemAtPath: url.path)
        }
    }

    func copyBinary(to url: URL) throws {
        try files.createDirectory(at: url.deletingLastPathComponent(), withIntermediateDirectories: true)
        try files.copyItem(at: URL(fileURLWithPath: "/usr/bin/true"), to: url)
    }

    /// Stubs that fail loudly and leave a marker, so a forbidden call is both a non-zero exit
    /// and a visible file.
    func makeFailingStubs(_ names: [String], in dir: URL) throws {
        for name in names {
            try write(
                "#!/bin/bash\necho \"\(name) $*\" >> \"\(root.path)/forbidden.log\"\n"
                    + "echo \"forbidden: \(name)\" >&2\nexit 99\n",
                to: dir.appendingPathComponent(name), executable: true
            )
        }
    }

    var forbiddenLog: String {
        (try? String(contentsOf: root.appendingPathComponent("forbidden.log"), encoding: .utf8)) ?? ""
    }

    func run(
        _ arguments: [String], path: URL, environment: [String: String] = [:]
    ) throws -> (status: Int32, output: String) {
        let process = Process()
        let pipe = Pipe()
        process.executableURL = URL(fileURLWithPath: "/bin/bash")
        process.arguments = [packageSh.path] + arguments
        process.environment = [
            "PATH": "\(path.path):/usr/bin:/bin", "HOME": root.path,
            "SOTTO_DIST_DIR": root.appendingPathComponent("dist").path,
            "SOTTO_TEST_TOOL_DIR": path.path,
        ].merging(environment) { _, new in new }
        process.currentDirectoryURL = root
        process.standardOutput = pipe
        process.standardError = pipe
        try process.run()
        let data = pipe.fileHandleForReading.readDataToEndOfFile()
        process.waitUntilExit()
        return (process.terminationStatus, String(bytes: data, encoding: .utf8) ?? "")
    }

    func sha256(of url: URL) throws -> String {
        let out = try shell("/usr/bin/shasum", ["-a", "256", url.path])
        return String(out.split(separator: " ")[0])
    }

    @discardableResult
    func shell(_ tool: String, _ arguments: [String]) throws -> String {
        let process = Process()
        let pipe = Pipe()
        process.executableURL = URL(fileURLWithPath: tool)
        process.arguments = arguments
        process.standardOutput = pipe
        process.standardError = pipe
        try process.run()
        let data = pipe.fileHandleForReading.readDataToEndOfFile()
        process.waitUntilExit()
        return String(bytes: data, encoding: .utf8) ?? ""
    }

    let plist = """
    <?xml version="1.0" encoding="UTF-8"?>
    <plist version="1.0"><dict>
    <key>CFBundleShortVersionString</key><string>9.9.9</string>
    <key>CFBundleExecutable</key><string>SottoMenuBar</string>
    </dict></plist>
    """

    /// Stub compile tools: swift, cargo and uv succeed and produce just enough for the script.
    func makeBuildStubs() throws -> (path: URL, environment: [String: String]) {
        let stubs = root.appendingPathComponent("stubs")
        let swiftBin = root.appendingPathComponent("swift-bin")
        try copyBinary(to: swiftBin.appendingPathComponent("SottoMenuBar"))
        try write(
            """
            #!/bin/bash
            case "$1" in
            executable-name) echo SottoMenuBar ;;
            app-name) echo sotto.app ;;
            info-plist) cat <<'PLIST'
            \(plist)
            PLIST
            ;;
            esac
            """,
            to: swiftBin.appendingPathComponent("sotto-package"), executable: true
        )
        try write(
            "#!/bin/bash\n[[ \"$*\" == *--show-bin-path* ]] && echo \"\(swiftBin.path)\"\nexit 0\n",
            to: stubs.appendingPathComponent("swift"), executable: true
        )
        let cargoTarget = root.appendingPathComponent("cargo-target")
        try copyBinary(to: cargoTarget.appendingPathComponent("release/sotto-sidecar"))
        try write("#!/bin/bash\nexit 0\n", to: stubs.appendingPathComponent("cargo"), executable: true)
        try write("#!/bin/bash\necho v1\n", to: stubs.appendingPathComponent("uv"), executable: true)
        try makeFailingStubs(["codesign", "security", "xcrun", "hdiutil", "spctl", "ditto"], in: stubs)

        let orchestrator = root.appendingPathComponent("prebuilt/sotto-orchestrator")
        try copyBinary(to: orchestrator.appendingPathComponent("sotto-orchestrator"))
        try copyBinary(to: orchestrator.appendingPathComponent("_internal/libpython.dylib"))
        try write("{}", to: orchestrator.appendingPathComponent("_internal/data.json"))
        let recognizer = root.appendingPathComponent("prebuilt/sotto-recognizer")
        try copyBinary(to: recognizer.appendingPathComponent("sotto-recognizer"))
        try copyBinary(to: recognizer.appendingPathComponent("_internal/libopus.0.dylib"))
        return (stubs, [
            "CARGO_TARGET_DIR": cargoTarget.path,
            "SOTTO_RECOGNIZER_BIN": recognizer.path,
            "SOTTO_ORCHESTRATOR_BIN": orchestrator.path,
        ])
    }

    var unsignedDir: URL {
        root.appendingPathComponent("dist/unsigned")
    }

    func codesignStub(log: URL) -> String {
        let signed = root.appendingPathComponent("signed.list").path
        return """
        #!/bin/bash
        signed="\(signed)"
        touch "$signed"
        case "$1" in
        --verify) grep -qxF "${@: -1}" "$signed"; exit $? ;;
        -d*)
            file="${@: -1}"
            if grep -qxF "$file" "$signed"; then
                echo "flags=0x10000(runtime)" >&2
                echo "Timestamp=Nov 29, 2026 at 12:00:00" >&2
                exit 0
            fi
            exit 1 ;;
        esac
        echo "codesign $*" >> "\(log.path)"
        echo "${@: -1}" >> "$signed"
        """
    }

    /// Stubs for the sign phase: codesign, hdiutil, xcrun, stapler and spctl log to one file;
    /// every dependency-build tool fails.
    func makeSignStubs() throws -> SignStubs {
        let stubs = root.appendingPathComponent("sign-stubs")
        let log = root.appendingPathComponent("sign.log")
        try write(codesignStub(log: log), to: stubs.appendingPathComponent("codesign"), executable: true)
        try write(
            "#!/bin/bash\necho \"hdiutil $*\" >> \"\(log.path)\"\nfor last; do :; done\ntouch \"$last\"\n",
            to: stubs.appendingPathComponent("hdiutil"), executable: true
        )
        for name in ["xcrun", "spctl"] {
            try write(
                "#!/bin/bash\necho \"\(name) $*\" >> \"\(log.path)\"\n",
                to: stubs.appendingPathComponent(name), executable: true
            )
        }
        try makeFailingStubs(
            ["swift", "cargo", "uv", "pip", "pip3", "python", "python3", "gradle", "gradlew", "npm", "npx"],
            in: stubs
        )
        return SignStubs(path: stubs, log: log)
    }

    /// A fake unsigned app, tarred the way the build phase tars it. Returns the tar and its hash.
    func makeUnsignedTar() throws -> (tar: URL, sha: String) {
        let staging = root.appendingPathComponent("staging")
        let contents = staging.appendingPathComponent("sotto.app/Contents")
        try write(plist, to: contents.appendingPathComponent("Info.plist"))
        try copyBinary(to: contents.appendingPathComponent("MacOS/SottoMenuBar"))
        try copyBinary(to: contents.appendingPathComponent("MacOS/sotto-sidecar"))
        let orchestrator = contents.appendingPathComponent("Resources/sotto-orchestrator")
        try copyBinary(to: orchestrator.appendingPathComponent("sotto-orchestrator"))
        try copyBinary(to: orchestrator.appendingPathComponent("_internal/libpython.dylib"))
        let tar = root.appendingPathComponent("in/sotto-unsigned.tar")
        try files.createDirectory(at: tar.deletingLastPathComponent(), withIntermediateDirectories: true)
        try shell("/usr/bin/tar", ["-cf", tar.path, "-C", staging.path, "sotto.app"])
        return try (tar, sha256(of: tar))
    }

    // MARK: source helpers

    func functionBody(_ name: String) throws -> String {
        let text = try String(contentsOf: packageSh, encoding: .utf8)
        let start = try XCTUnwrap(text.range(of: "\n\(name)() {\n"), "no function \(name)")
        let rest = text[start.upperBound...]
        let end = try XCTUnwrap(rest.range(of: "\n}\n"), "unterminated function \(name)")
        let body = String(rest[..<end.lowerBound])
        // Comments may name what the phase must not do; only code counts.
        return body.split(separator: "\n").filter { !$0.trimmingCharacters(in: .whitespaces).hasPrefix("#") }
            .joined(separator: "\n")
    }

    func assertRefusedBeforeSigning(
        _ result: SignResult, message: String,
        file: StaticString = #filePath, line: UInt = #line
    ) {
        XCTAssertNotEqual(result.status, 0, result.output, file: file, line: line)
        XCTAssertTrue(result.output.contains(message), result.output, file: file, line: line)
        XCTAssertFalse(
            files.fileExists(atPath: root.appendingPathComponent("signed.list").path), "codesign ran",
            file: file, line: line
        )
        XCTAssertFalse(files.fileExists(atPath: result.stubs.log.path), "a signing tool ran", file: file, line: line)
        XCTAssertFalse(
            files.fileExists(atPath: root.appendingPathComponent("dist/sotto.app").path), "app left in dist",
            file: file, line: line
        )
    }
}
