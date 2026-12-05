// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

import Foundation

/// What a command printed and how it ended.
public struct CommandResult: Sendable, Equatable {
    /// The exit status; 0 is success.
    public let status: Int32
    /// Everything the command wrote to stdout.
    public let standardOutput: Data

    /// Creates a result.
    ///
    /// Arguments:
    ///     status: The exit status.
    ///     standardOutput: The captured stdout.
    public init(status: Int32, standardOutput: Data) {
        self.status = status
        self.standardOutput = standardOutput
    }

    /// stdout as trimmed text.
    public var text: String {
        (String(bytes: standardOutput, encoding: .utf8) ?? "")
            .trimmingCharacters(in: .whitespacesAndNewlines)
    }
}

/// Runs the command-line tools the install needs.
///
/// A seam, so the install sequence (what is mounted, what is verified, in what order,
/// what the swap helper is told to do) is asserted in the unit gate rather than only
/// discovered on a real Mac with a real disk image.
public protocol CommandRunner: Sendable {
    /// Runs a command to completion and returns its result.
    ///
    /// Arguments:
    ///     executable: The absolute path of the tool.
    ///     arguments: Its arguments.
    func run(_ executable: String, _ arguments: [String]) async throws -> CommandResult

    /// Starts a command and returns without waiting for it.
    ///
    /// Arguments:
    ///     executable: The absolute path of the tool.
    ///     arguments: Its arguments.
    func spawn(_ executable: String, _ arguments: [String]) throws
}

/// Installs a verified release image.
public protocol UpdateInstaller: Sendable {
    /// Installs the app inside a verified disk image and arranges the relaunch.
    ///
    /// Arguments:
    ///     diskImage: The verified `.dmg` on disk.
    func install(_ diskImage: URL) async throws
}

/// Why an install stopped.
public enum InstallError: Error, Equatable {
    /// The disk image would not mount, or mounted nowhere readable.
    case attachFailed
    /// The image holds no app bundle where one is expected.
    case noApplicationInImage
    /// The bundle in the image is not this app.
    case identityMismatch
    /// The bundle in the image has no valid code signature.
    case notSigned
    /// The new bundle could not be copied out of the image.
    case copyFailed
    /// The swap helper could not be started.
    case launchFailed
}

/// Replaces the running app with the one inside a verified disk image.
///
/// The Ed25519 check already happened (`SottoUpdateService.download`) and remains the
/// trust anchor; this stage adds the sanity checks that a correctly signed image still
/// has to hold this app and nothing broken. It mounts read-only and without Finder,
/// checks that the bundle inside carries sotto's own identifier and an internally valid
/// code signature (`codesign --verify` accepts an ad-hoc signature, so this catches a
/// corrupt or half-copied bundle, not an impostor), copies it out to staging, and only
/// then unmounts.
///
/// The swap itself cannot happen in-process: macOS will not let a running bundle
/// replace itself. So the last step hands a small shell helper the work, detached: it
/// waits for this process to exit, moves the live app aside (rather than deleting it,
/// so a failed copy is recoverable), copies the new one into place, and relaunches. The
/// caller quits right after, which is what releases the bundle.
public struct DiskImageInstaller: UpdateInstaller {
    private let installedAppURL: URL
    private let bundleIdentifier: String
    private let runner: CommandRunner
    private let stagingDirectory: URL
    private let processIdentifier: Int32

    private static let hdiutil = "/usr/bin/hdiutil"
    private static let plutil = "/usr/bin/plutil"
    private static let codesign = "/usr/bin/codesign"
    private static let ditto = "/usr/bin/ditto"
    private static let shell = "/bin/sh"

    /// Creates an installer.
    ///
    /// Arguments:
    ///     installedAppURL: Where the running app lives, and where the new one goes.
    ///     bundleIdentifier: The identifier the image's bundle must carry.
    ///     runner: The command seam.
    ///     stagingDirectory: Where the new bundle is copied before the swap.
    ///     processIdentifier: The pid the swap helper waits on.
    public init(
        installedAppURL: URL,
        bundleIdentifier: String,
        runner: CommandRunner,
        stagingDirectory: URL,
        processIdentifier: Int32
    ) {
        self.installedAppURL = installedAppURL
        self.bundleIdentifier = bundleIdentifier
        self.runner = runner
        self.stagingDirectory = stagingDirectory
        self.processIdentifier = processIdentifier
    }

    public func install(_ diskImage: URL) async throws {
        let mountPoint = try await attach(diskImage)
        let staged: URL
        do {
            staged = try await stage(from: mountPoint)
        } catch {
            await detach(mountPoint)
            throw error
        }
        await detach(mountPoint)
        try swap(from: staged)
    }

    // MARK: - Steps

    /// Mounts the image and returns its mount point.
    private func attach(_ diskImage: URL) async throws -> String {
        let result = try await runner.run(Self.hdiutil, [
            "attach", diskImage.path, "-nobrowse", "-readonly", "-noverify", "-plist",
        ])
        guard result.status == 0, let mountPoint = Self.mountPoint(inPlist: result.standardOutput) else {
            throw InstallError.attachFailed
        }
        return mountPoint
    }

    /// Verifies the bundle in the image and copies it into staging.
    private func stage(from mountPoint: String) async throws -> URL {
        let appName = installedAppURL.lastPathComponent
        let mountedApp = "\(mountPoint)/\(Self.imageEntry(named: appName, in: mountPoint))"

        let identity = try await runner.run(Self.plutil, [
            "-extract", "CFBundleIdentifier", "raw", "-o", "-", "\(mountedApp)/Contents/Info.plist",
        ])
        guard identity.status == 0 else {
            throw InstallError.noApplicationInImage
        }
        guard identity.text == bundleIdentifier else {
            throw InstallError.identityMismatch
        }

        let signature = try await runner.run(Self.codesign, ["--verify", "--deep", "--strict", mountedApp])
        guard signature.status == 0 else {
            throw InstallError.notSigned
        }

        let staged = stagingDirectory.appendingPathComponent(appName)
        let copy = try await runner.run(Self.ditto, [mountedApp, staged.path])
        guard copy.status == 0 else {
            throw InstallError.copyFailed
        }
        return staged
    }

    /// Unmounts the image, best effort: a stuck mount must not fail a good install.
    private func detach(_ mountPoint: String) async {
        _ = try? await runner.run(Self.hdiutil, ["detach", mountPoint, "-quiet"])
    }

    /// Starts the detached helper that performs the swap once this process exits.
    private func swap(from staged: URL) throws {
        do {
            try runner.spawn(Self.shell, ["-c", swapScript(staged: staged)])
        } catch {
            throw InstallError.launchFailed
        }
    }

    /// The helper script that runs after this process exits.
    ///
    /// It re-checks the staged bundle first: everything verified so far was verified
    /// before the quit, and the staging directory sits unattended for the whole quit
    /// sequence. Then it moves the live app aside (never deletes it first), copies the
    /// new one in, rolls back if the copy fails, and relaunches. Every exit path ends by
    /// launching whichever bundle is in place, so a failed swap leaves the user with a
    /// running sotto rather than a Mac with none.
    func swapScript(staged: URL) -> String {
        let live = Self.quoted(installedAppURL.path)
        let backup = Self.quoted("\(installedAppURL.path).sotto-old")
        let new = Self.quoted(staged.path)
        let newPlist = Self.quoted("\(staged.path)/Contents/Info.plist")
        let staging = Self.quoted(stagingDirectory.path)
        let identifier = Self.quoted(bundleIdentifier)
        return """
        while /bin/kill -0 \(processIdentifier) 2>/dev/null; do /bin/sleep 0.2; done
        /bin/sleep 0.5
        staged_id=$(/usr/bin/plutil -extract CFBundleIdentifier raw -o - \(newPlist) 2>/dev/null)
        if [ "$staged_id" != \(identifier) ]; then /usr/bin/open \(live); exit 1; fi
        if ! /usr/bin/codesign --verify --deep --strict \(new) 2>/dev/null; then
          /usr/bin/open \(live); exit 1
        fi
        /bin/rm -rf \(backup)
        if [ -d \(live) ]; then
          /bin/mv \(live) \(backup) || { /usr/bin/open \(live); exit 1; }
        fi
        if /usr/bin/ditto \(new) \(live); then
          /bin/rm -rf \(backup) \(staging)
        else
          /bin/rm -rf \(live)
          if [ -d \(backup) ]; then /bin/mv \(backup) \(live); fi
        fi
        /usr/bin/open \(live)
        """
    }

    // MARK: - Helpers

    /// The entry in the mounted image that matches `name`, compared without regard to case.
    ///
    /// An install made before the app was renamed to `sotto.app` is still called `Sotto.app`,
    /// while the image now holds `sotto.app`. A case-insensitive volume would resolve either
    /// spelling, a case-sensitive one would not, so the lookup never relies on the volume.
    /// Falls back to `name` itself when the directory cannot be listed or has no match.
    static func imageEntry(named name: String, in directory: String) -> String {
        let entries = (try? FileManager.default.contentsOfDirectory(atPath: directory)) ?? []
        if entries.contains(name) {
            return name
        }
        return entries.first { $0.caseInsensitiveCompare(name) == .orderedSame } ?? name
    }

    /// The first mount point in an `hdiutil attach -plist` reply, or nil.
    static func mountPoint(inPlist data: Data) -> String? {
        guard let plist = try? PropertyListSerialization.propertyList(from: data, format: nil),
              let root = plist as? [String: Any],
              let entities = root["system-entities"] as? [[String: Any]]
        else {
            return nil
        }
        return entities
            .compactMap { $0["mount-point"] as? String }
            .first { !$0.isEmpty }
    }

    /// A path as a single-quoted shell word, safe for any character but a NUL.
    static func quoted(_ value: String) -> String {
        "'" + value.replacingOccurrences(of: "'", with: #"'\''"#) + "'"
    }
}
