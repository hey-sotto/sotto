// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

import Foundation
@testable import Updater
import XCTest

/// One command the installer asked for.
private struct RecordedCommand: Equatable {
    let executable: String
    let arguments: [String]
    let detached: Bool
}

/// A `CommandRunner` that records every call and replays scripted results.
private final class FakeCommandRunner: CommandRunner, @unchecked Sendable {
    /// Results by the first argument (the subcommand), falling back to success.
    var results: [String: CommandResult] = [:]
    private(set) var commands: [RecordedCommand] = []

    func run(_ executable: String, _ arguments: [String]) async throws -> CommandResult {
        commands.append(RecordedCommand(executable: executable, arguments: arguments, detached: false))
        return results[arguments.first ?? ""] ?? CommandResult(status: 0, standardOutput: Data())
    }

    func spawn(_ executable: String, _ arguments: [String]) throws {
        commands.append(RecordedCommand(executable: executable, arguments: arguments, detached: true))
    }

    /// The recorded call to an executable, or nil.
    func call(to executable: String, subcommand: String? = nil) -> RecordedCommand? {
        commands.first {
            $0.executable.hasSuffix(executable) && (subcommand == nil || $0.arguments.first == subcommand)
        }
    }
}

/// An `hdiutil attach -plist` reply mounting at `/private/tmp/dmg.XXXX`.
private func attachOutput(mountPoint: String = "/private/tmp/dmg.abc") -> CommandResult {
    let plist = """
    <?xml version="1.0" encoding="UTF-8"?>
    <!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
    <plist version="1.0"><dict><key>system-entities</key><array>
      <dict><key>content-hint</key><string>GUID_partition_scheme</string>
            <key>dev-entry</key><string>/dev/disk9</string></dict>
      <dict><key>dev-entry</key><string>/dev/disk9s1</string>
            <key>mount-point</key><string>\(mountPoint)</string></dict>
    </array></dict></plist>
    """
    return CommandResult(status: 0, standardOutput: Data(plist.utf8))
}

final class DiskImageInstallerTests: XCTestCase {
    private let diskImage = URL(fileURLWithPath: "/tmp/sotto-updates/sotto-1.0.0.dmg")
    private let installed = URL(fileURLWithPath: "/Applications/sotto.app")
    private let staging = URL(fileURLWithPath: "/tmp/sotto-updates/staging")

    private func makeInstaller(_ runner: FakeCommandRunner) -> DiskImageInstaller {
        DiskImageInstaller(
            installedAppURL: installed,
            bundleIdentifier: "com.doyled-it.sotto.macapp",
            runner: runner,
            stagingDirectory: staging,
            processIdentifier: 4242
        )
    }

    private func readyRunner(bundleIdentifier: String = "com.doyled-it.sotto.macapp") -> FakeCommandRunner {
        let runner = FakeCommandRunner()
        runner.results["attach"] = attachOutput()
        runner.results["-extract"] = CommandResult(
            status: 0,
            standardOutput: Data("\(bundleIdentifier)\n".utf8)
        )
        return runner
    }

    func testMountsTheImageReadOnlyAndWithoutTouchingFinder() async throws {
        let runner = readyRunner()
        try await makeInstaller(runner).install(diskImage)

        let attach = try XCTUnwrap(runner.call(to: "hdiutil", subcommand: "attach"))
        XCTAssertEqual(attach.executable, "/usr/bin/hdiutil")
        XCTAssertEqual(
            attach.arguments,
            ["attach", diskImage.path, "-nobrowse", "-readonly", "-noverify", "-plist"]
        )
    }

    func testChecksTheMountedAppsIdentityAndSignatureBeforeCopying() async throws {
        let runner = readyRunner()
        try await makeInstaller(runner).install(diskImage)

        let identity = try XCTUnwrap(runner.call(to: "plutil"))
        XCTAssertEqual(identity.arguments, [
            "-extract", "CFBundleIdentifier", "raw", "-o", "-",
            "/private/tmp/dmg.abc/sotto.app/Contents/Info.plist",
        ])
        let codesign = try XCTUnwrap(runner.call(to: "codesign"))
        XCTAssertEqual(codesign.arguments, [
            "--verify", "--deep", "--strict", "/private/tmp/dmg.abc/sotto.app",
        ])

        // Order matters: nothing is copied out of the image until both checks pass.
        let order = runner.commands.map(\.executable)
        let ditto = try XCTUnwrap(order.firstIndex(of: "/usr/bin/ditto"))
        XCTAssertLessThan(try XCTUnwrap(order.firstIndex(of: "/usr/bin/plutil")), ditto)
        XCTAssertLessThan(try XCTUnwrap(order.firstIndex(of: "/usr/bin/codesign")), ditto)
    }

    func testRefusesAnImageCarryingSomebodyElsesApp() async {
        let runner = readyRunner(bundleIdentifier: "com.evil.other")
        await assertThrows(InstallError.identityMismatch) {
            try await self.makeInstaller(runner).install(self.diskImage)
        }
        XCTAssertNil(runner.call(to: "ditto"), "nothing is copied from a foreign image")
        XCTAssertNotNil(runner.call(to: "hdiutil", subcommand: "detach"), "the image is still unmounted")
    }

    func testRefusesAnUnsignedOrBrokenBundle() async {
        let runner = readyRunner()
        runner.results["--verify"] = CommandResult(status: 1, standardOutput: Data())
        await assertThrows(InstallError.notSigned) {
            try await self.makeInstaller(runner).install(self.diskImage)
        }
        XCTAssertNil(runner.call(to: "ditto"))
        XCTAssertNotNil(runner.call(to: "hdiutil", subcommand: "detach"))
    }

    func testReportsAnImageWithNoAppInIt() async {
        let runner = readyRunner()
        runner.results["-extract"] = CommandResult(status: 1, standardOutput: Data())
        await assertThrows(InstallError.noApplicationInImage) {
            try await self.makeInstaller(runner).install(self.diskImage)
        }
        XCTAssertNotNil(runner.call(to: "hdiutil", subcommand: "detach"))
    }

    func testReportsAnImageThatWillNotMount() async {
        let runner = FakeCommandRunner()
        runner.results["attach"] = CommandResult(status: 1, standardOutput: Data())
        await assertThrows(InstallError.attachFailed) {
            try await self.makeInstaller(runner).install(self.diskImage)
        }

        let noMountPoint = FakeCommandRunner()
        noMountPoint.results["attach"] = CommandResult(
            status: 0,
            standardOutput: Data("<plist version=\"1.0\"><dict/></plist>".utf8)
        )
        await assertThrows(InstallError.attachFailed) {
            try await self.makeInstaller(noMountPoint).install(self.diskImage)
        }
    }

    func testStagesTheNewAppAndUnmountsBeforeTheSwap() async throws {
        let runner = readyRunner()
        try await makeInstaller(runner).install(diskImage)

        let ditto = try XCTUnwrap(runner.call(to: "ditto"))
        XCTAssertEqual(ditto.arguments, [
            "/private/tmp/dmg.abc/sotto.app", staging.appendingPathComponent("sotto.app").path,
        ])
        let copy = try XCTUnwrap(runner.commands.firstIndex { $0.executable == "/usr/bin/ditto" })
        let detach = try XCTUnwrap(runner.commands.firstIndex {
            $0.executable == "/usr/bin/hdiutil" && $0.arguments.first == "detach"
        })
        XCTAssertLessThan(copy, detach, "the image is unmounted only after the copy is out of it")
        XCTAssertEqual(runner.commands.last?.detached, true, "the swap helper outlives this process")
    }

    func testTheSwapHelperWaitsForThisProcessAndKeepsTheOldAppUntilItSucceeds() async throws {
        let runner = readyRunner()
        try await makeInstaller(runner).install(diskImage)

        let helper = try XCTUnwrap(runner.commands.last)
        XCTAssertTrue(helper.detached)
        XCTAssertEqual(helper.executable, "/bin/sh")
        let script = try XCTUnwrap(helper.arguments.last)
        XCTAssertEqual(helper.arguments.first, "-c")
        // It cannot replace a running bundle, so it waits for this pid to exit first.
        XCTAssertTrue(script.contains("kill -0 4242"), script)
        // The live app is moved aside, not deleted: a failed copy is recoverable.
        XCTAssertTrue(script.contains("/Applications/sotto.app.sotto-old"), script)
        XCTAssertTrue(script.contains("/usr/bin/ditto"), script)
        XCTAssertTrue(script.contains("/usr/bin/open"), script)
        // The live app is only ever removed after the copy that replaced it, on the
        // rollback path; nothing deletes it up front.
        let moveAside = try XCTUnwrap(script.range(of: "/bin/mv '/Applications/sotto.app'"))
        let copy = try XCTUnwrap(script.range(of: "/usr/bin/ditto"))
        let remove = try XCTUnwrap(script.range(of: "/bin/rm -rf '/Applications/sotto.app'"))
        XCTAssertLessThan(moveAside.lowerBound, copy.lowerBound)
        XCTAssertLessThan(copy.lowerBound, remove.lowerBound)
    }

    func testTheHelperRelaunchesEvenWhenItCannotSwap() async throws {
        // The failure to expect on a read-only or protected install location is the move
        // aside. If the helper gave up there, sotto would simply never come back.
        let runner = readyRunner()
        try await makeInstaller(runner).install(diskImage)

        let script = try XCTUnwrap(runner.commands.last?.arguments.last)
        let moveAside = try XCTUnwrap(script.range(of: "/bin/mv '/Applications/sotto.app'"))
        let rest = String(script[moveAside.upperBound...])
        let recovery = try XCTUnwrap(rest.range(of: "exit 1"))
        XCTAssertTrue(
            String(rest[..<recovery.upperBound]).contains("/usr/bin/open"),
            "the helper must relaunch the app it left in place: \(script)"
        )
    }

    func testTheHelperRechecksTheStagedBundleBeforeInstallingIt() async throws {
        // Everything verified so far was verified before the app quit; the staged copy
        // sits in a directory for the whole quit sequence, so the helper checks it again
        // immediately before it becomes the installed app.
        let runner = readyRunner()
        try await makeInstaller(runner).install(diskImage)

        let script = try XCTUnwrap(runner.commands.last?.arguments.last)
        let staged = staging.appendingPathComponent("sotto.app").path
        let recheck = try XCTUnwrap(script.range(of: "/usr/bin/codesign --verify --deep --strict '\(staged)'"))
        let copy = try XCTUnwrap(script.range(of: "/usr/bin/ditto '\(staged)'"))
        XCTAssertLessThan(recheck.lowerBound, copy.lowerBound)
        XCTAssertTrue(script.contains("com.doyled-it.sotto.macapp"), "identity is rechecked too")
    }

    func testQuotesPathsThatWouldOtherwiseBreakTheHelper() async throws {
        let runner = readyRunner()
        let installer = DiskImageInstaller(
            installedAppURL: URL(fileURLWithPath: "/Volumes/it's mine/sotto.app"),
            bundleIdentifier: "com.doyled-it.sotto.macapp",
            runner: runner,
            stagingDirectory: staging,
            processIdentifier: 7
        )
        try await installer.install(diskImage)

        let script = try XCTUnwrap(runner.commands.last?.arguments.last)
        XCTAssertTrue(script.contains(#"'/Volumes/it'\''s mine/sotto.app'"#), script)
    }

    func testImageEntryFindsTheRenamedBundleForAnOldCapitalizedInstall() throws {
        let dir = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try FileManager.default.createDirectory(
            at: dir.appendingPathComponent("sotto.app"), withIntermediateDirectories: true
        )
        defer { try? FileManager.default.removeItem(at: dir) }

        XCTAssertEqual(DiskImageInstaller.imageEntry(named: "Sotto.app", in: dir.path), "sotto.app")
        XCTAssertEqual(DiskImageInstaller.imageEntry(named: "sotto.app", in: dir.path), "sotto.app")
        XCTAssertEqual(DiskImageInstaller.imageEntry(named: "Other.app", in: dir.path), "Other.app")
    }

    /// Asserts an async call throws a specific `InstallError`.
    private func assertThrows(
        _ expected: InstallError,
        file: StaticString = #filePath,
        line: UInt = #line,
        _ body: @escaping () async throws -> Void
    ) async {
        do {
            try await body()
            XCTFail("expected \(expected)", file: file, line: line)
        } catch let error as InstallError {
            XCTAssertEqual(error, expected, file: file, line: line)
        } catch {
            XCTFail("expected \(expected), got \(error)", file: file, line: line)
        }
    }
}
