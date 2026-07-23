// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import Foundation

/// Answers whether a service helper is installed, by the same rule the runner launches
/// by.
///
/// First-run onboarding reports what is missing before anything is started, so it needs
/// the resolution the `ProcessServiceRunner` uses: trusted directories in priority
/// order (the signed app bundle first), never `PATH`. Sharing the rule is the point.
/// A check that consulted `PATH` would happily green-light a Homebrew binary the runner
/// then refuses to launch, or miss a bundled helper that is only inside the app.
public struct ExecutableLocator: Sendable {
    private let trustedDirectories: [URL]

    /// Creates a locator.
    ///
    /// - Parameter trustedDirectories: Directories searched, in priority order, for a
    ///   bare executable name. Defaults to the runner's own trusted list.
    public init(trustedDirectories: [URL] = ProcessServiceRunner.defaultTrustedDirectories) {
        self.trustedDirectories = trustedDirectories
    }

    /// Resolves an executable to its absolute location, or nil when it is not installed.
    ///
    /// Unlike the runner's resolution, an absolute path is checked rather than trusted:
    /// the runner hands a bad path to the OS and reports the launch failure, but a
    /// dependency check has to answer before anything is launched.
    ///
    /// - Parameter executable: An absolute path or a bare executable name.
    /// - Returns: The resolved URL, or nil when nothing runnable answers to the name.
    public func locate(_ executable: String) -> URL? {
        if executable.hasPrefix("/") {
            let absolute = URL(fileURLWithPath: executable)
            return Self.isRunnable(absolute) ? absolute : nil
        }
        for directory in trustedDirectories {
            let candidate = directory.appendingPathComponent(executable)
            if Self.isRunnable(candidate) {
                return candidate
            }
        }
        return nil
    }

    /// Whether an executable is installed and runnable.
    ///
    /// - Parameter executable: An absolute path or a bare executable name.
    public func isInstalled(_ executable: String) -> Bool {
        locate(executable) != nil
    }

    /// Whether a path is an existing, executable regular file (not a directory).
    private static func isRunnable(_ url: URL) -> Bool {
        let fileManager = FileManager.default
        var isDirectory: ObjCBool = false
        return fileManager.fileExists(atPath: url.path, isDirectory: &isDirectory)
            && !isDirectory.boolValue
            && fileManager.isExecutableFile(atPath: url.path)
    }
}
