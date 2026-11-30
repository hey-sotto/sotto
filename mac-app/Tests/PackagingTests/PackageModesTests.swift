// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import Foundation
import XCTest

/// Drives `scripts/package.sh build` and `package.sh sign` (the build/sign split) against stub
/// tools on PATH. The build phase runs dependency code (swift, cargo, uv) and must never touch
/// signing material; the sign phase touches signing material and must run no dependency code.
final class PackageModesTests: XCTestCase {
    private var root: URL!
    private let files = FileManager.default

    private var macApp: URL {
        URL(fileURLWithPath: #filePath)
            .deletingLastPathComponent() // PackagingTests
            .deletingLastPathComponent() // Tests
            .deletingLastPathComponent() // mac-app
    }

    private var packageSh: URL {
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

    private func write(_ text: String, to url: URL, executable: Bool = false) throws {
        try files.createDirectory(at: url.deletingLastPathComponent(), withIntermediateDirectories: true)
        try Data(text.utf8).write(to: url)
        if executable {
            try files.setAttributes([.posixPermissions: 0o755], ofItemAtPath: url.path)
        }
    }

    private func copyBinary(to url: URL) throws {
        try files.createDirectory(at: url.deletingLastPathComponent(), withIntermediateDirectories: true)
        try files.copyItem(at: URL(fileURLWithPath: "/usr/bin/true"), to: url)
    }

    /// Stubs that fail loudly and leave a marker, so a forbidden call is both a non-zero exit
    /// and a visible file.
    private func makeFailingStubs(_ names: [String], in dir: URL) throws {
        for name in names {
            try write(
                "#!/bin/bash\necho \"\(name) $*\" >> \"\(root.path)/forbidden.log\"\necho \"forbidden: \(name)\" >&2\nexit 99\n",
                to: dir.appendingPathComponent(name), executable: true
            )
        }
    }

    private var forbiddenLog: String {
        (try? String(contentsOf: root.appendingPathComponent("forbidden.log"), encoding: .utf8)) ?? ""
    }

    private func run(
        _ arguments: [String], path: URL, environment: [String: String] = [:]
    ) throws -> (status: Int32, output: String) {
        let process = Process()
        let pipe = Pipe()
        process.executableURL = URL(fileURLWithPath: "/bin/bash")
        process.arguments = [packageSh.path] + arguments
        process.environment = [
            "PATH": "\(path.path):/usr/bin:/bin", "HOME": root.path,
            "SOTTO_DIST_DIR": root.appendingPathComponent("dist").path,
        ].merging(environment) { _, new in new }
        process.currentDirectoryURL = root
        process.standardOutput = pipe
        process.standardError = pipe
        try process.run()
        let data = pipe.fileHandleForReading.readDataToEndOfFile()
        process.waitUntilExit()
        return (process.terminationStatus, String(bytes: data, encoding: .utf8) ?? "")
    }

    private func sha256(of url: URL) throws -> String {
        let out = try shell("/usr/bin/shasum", ["-a", "256", url.path])
        return String(out.split(separator: " ")[0])
    }

    @discardableResult
    private func shell(_ tool: String, _ arguments: [String]) throws -> String {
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

    // MARK: build phase

    private let plist = """
    <?xml version="1.0" encoding="UTF-8"?>
    <plist version="1.0"><dict>
    <key>CFBundleShortVersionString</key><string>9.9.9</string>
    <key>CFBundleExecutable</key><string>SottoMenuBar</string>
    </dict></plist>
    """

    /// Stub compile tools: swift, cargo and uv succeed and produce just enough for the script.
    private func makeBuildStubs() throws -> (path: URL, environment: [String: String]) {
        let stubs = root.appendingPathComponent("stubs")
        let swiftBin = root.appendingPathComponent("swift-bin")
        try copyBinary(to: swiftBin.appendingPathComponent("SottoMenuBar"))
        try write(
            """
            #!/bin/bash
            case "$1" in
            executable-name) echo SottoMenuBar ;;
            app-name) echo Sotto.app ;;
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
        return (stubs, [
            "CARGO_TARGET_DIR": cargoTarget.path,
            "SOTTO_ORCHESTRATOR_BIN": orchestrator.path,
        ])
    }

    private var unsignedDir: URL {
        root.appendingPathComponent("dist/unsigned")
    }

    func testTheBuildPhaseProducesATarAndAManifestAndNeverTouchesSigningTools() throws {
        let stubs = try makeBuildStubs()
        // Signing material in the environment must be neither read nor needed.
        var environment = stubs.environment
        environment["SOTTO_CODESIGN_IDENTITY"] = "Developer ID Application: Should Not Be Read"
        environment["SOTTO_NOTARY_KEY"] = "/nonexistent.p8"
        environment["SOTTO_SIGN_P12_PASSWORD"] = "hunter2"
        let result = try run(["build"], path: stubs.path, environment: environment)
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

    private func codesignStub(log: URL) -> String {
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
    private func makeSignStubs() throws -> (path: URL, log: URL) {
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
        return (stubs, log)
    }

    /// A fake unsigned app, tarred the way the build phase tars it. Returns the tar and its hash.
    private func makeUnsignedTar() throws -> (tar: URL, sha: String) {
        let staging = root.appendingPathComponent("staging")
        let contents = staging.appendingPathComponent("Sotto.app/Contents")
        try write(plist, to: contents.appendingPathComponent("Info.plist"))
        try copyBinary(to: contents.appendingPathComponent("MacOS/SottoMenuBar"))
        try copyBinary(to: contents.appendingPathComponent("MacOS/sotto-sidecar"))
        let orchestrator = contents.appendingPathComponent("Resources/sotto-orchestrator")
        try copyBinary(to: orchestrator.appendingPathComponent("sotto-orchestrator"))
        try copyBinary(to: orchestrator.appendingPathComponent("_internal/libpython.dylib"))
        let tar = root.appendingPathComponent("in/Sotto-unsigned.tar")
        try files.createDirectory(at: tar.deletingLastPathComponent(), withIntermediateDirectories: true)
        try shell("/usr/bin/tar", ["-cf", tar.path, "-C", staging.path, "Sotto.app"])
        return try (tar, sha256(of: tar))
    }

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
        let key = root.appendingPathComponent("AuthKey.p8")
        try write("not a key", to: key)
        let result = try run(
            ["sign", "--input", input.tar.path, "--sha256", input.sha], path: stubs.path,
            environment: [
                "SOTTO_CODESIGN_IDENTITY": "Developer ID Application: Test (ABCDE12345)",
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

    // MARK: source helpers

    private func functionBody(_ name: String) throws -> String {
        let text = try String(contentsOf: packageSh, encoding: .utf8)
        let start = try XCTUnwrap(text.range(of: "\n\(name)() {\n"), "no function \(name)")
        let rest = text[start.upperBound...]
        let end = try XCTUnwrap(rest.range(of: "\n}\n"), "unterminated function \(name)")
        let body = String(rest[..<end.lowerBound])
        // Comments may name what the phase must not do; only code counts.
        return body.split(separator: "\n").filter { !$0.trimmingCharacters(in: .whitespaces).hasPrefix("#") }
            .joined(separator: "\n")
    }
}
