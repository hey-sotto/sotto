// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import Foundation

/// A handle to a launched service process.
///
/// The supervisor holds one of these per running service to check liveness and to
/// tear the process down. It hides `Process` so the supervisor and its tests depend
/// on behavior, not on Foundation's process type. It is class-bound so the supervisor
/// can compare handles by identity and tell one launch from another.
public protocol RunningService: AnyObject, Sendable {
    /// Whether the underlying process is still alive.
    var isRunning: Bool { get }

    /// The child's pid, which is what the process sampler reads telemetry by.
    var processIdentifier: Int32 { get }

    /// Requests termination of the process.
    func terminate()
}

/// Launches a service process from its spec.
///
/// Injecting this lets the supervisor be tested against a fake runner without ever
/// spawning a real process.
public protocol ServiceRunner: Sendable {
    /// Launches the process described by `spec`.
    ///
    /// - Parameter spec: The service to launch.
    /// - Returns: A handle to the launched process.
    /// - Throws: If the process could not be spawned.
    func launch(_ spec: ServiceSpec) throws -> RunningService
}

/// A `Foundation.Process`-backed running service.
///
/// `Process` is not `Sendable`; access is confined to the supervisor actor and the
/// wrapper only reads a flag or sends a terminate signal, so the unchecked conformance
/// is sound here.
final class ProcessRunningService: RunningService, @unchecked Sendable {
    private let process: Process
    /// The log tap, held here because the pipes' read handlers reference it weakly. The
    /// handle is what outlives `launch`, so it is what has to own the tap; without this
    /// the tap would deallocate the moment `launch` returned and nothing would ever be
    /// captured.
    private let tap: ProcessLogTap?

    init(process: Process, tap: ProcessLogTap? = nil) {
        self.process = process
        self.tap = tap
    }

    var isRunning: Bool {
        process.isRunning
    }

    var processIdentifier: Int32 {
        process.processIdentifier
    }

    func terminate() {
        if process.isRunning {
            process.terminate()
        }
    }
}

/// An error resolving or launching a service process.
public enum ServiceRunnerError: Error, Equatable {
    /// No executable named `executable` was found in any trusted directory.
    case executableNotFound(String)
}

/// The production runner: spawns each service as a child process.
///
/// The executable is resolved to an absolute path inside a fixed list of trusted
/// directories (the signed app bundle first, then the standard system and package
/// manager locations), never against the inherited `PATH`. Launching through
/// `/usr/bin/env` with a bare name was a PATH-hijacking hole: a trojan binary named
/// `ollama` or `sotto-sidecar` in a user-writable directory that preceded the real
/// install on `PATH` would run with the supervisor's privileges. These are the
/// security-sensitive daemons (the inference server, the orchestrator, the iroh
/// sidecar that holds the trust keys), so resolution must not consult `PATH`. The
/// child's own `PATH` is likewise sanitized to the trusted list so a helper that
/// itself resolves a subprocess by name cannot be hijacked either. The spec's
/// environment overrides are layered on top so a service inherits the base
/// environment and gets its SOTTO-specific values.
public struct ProcessServiceRunner: ServiceRunner {
    private let trustedDirectories: [URL]
    private let logSink: ServiceLogSink?

    /// Creates a process runner.
    ///
    /// - Parameters:
    ///   - trustedDirectories: The directories, in priority order, searched to resolve a
    ///     bare executable name to an absolute path. Defaults to the app bundle followed
    ///     by the standard system and package-manager locations.
    ///   - logSink: Where to send the child's stdout and stderr, or nil to leave both
    ///     inherited (the child writes to the supervisor's own console). Defaults to nil.
    public init(
        trustedDirectories: [URL] = ProcessServiceRunner.defaultTrustedDirectories,
        logSink: ServiceLogSink? = nil
    ) {
        self.trustedDirectories = trustedDirectories
        self.logSink = logSink
    }

    public func launch(_ spec: ServiceSpec) throws -> RunningService {
        let executableURL = try Self.resolveExecutable(
            spec.executable, trustedDirectories: trustedDirectories
        )
        let process = Process()
        process.executableURL = executableURL
        process.arguments = spec.arguments

        var environment = ProcessInfo.processInfo.environment
        // Pin the child's PATH to the trusted list so nothing it spawns is hijacked
        // via an inherited, possibly user-writable, PATH entry.
        environment["PATH"] = trustedDirectories.map(\.path).joined(separator: ":")
        for (key, value) in spec.environment {
            environment[key] = value
        }
        process.environment = environment

        let tap = logSink.map { ProcessLogTap(service: spec.service, sink: $0) }
        tap?.attach(to: process)

        do {
            try process.run()
        } catch {
            // The pipes exist but nothing will ever write to them; drop the handlers so
            // they cannot keep the tap (and its file descriptors) alive forever.
            tap?.detach()
            throw error
        }
        return ProcessRunningService(process: process, tap: tap)
    }

    /// Resolves an executable to an absolute URL without consulting `PATH`.
    ///
    /// An absolute path is used verbatim. A bare name is looked up only in the trusted
    /// directories, in order, and the first executable regular file wins.
    ///
    /// - Parameters:
    ///   - executable: An absolute path or a bare executable name.
    ///   - trustedDirectories: The directories to search for a bare name.
    /// - Returns: The resolved absolute executable URL.
    /// - Throws: `ServiceRunnerError.executableNotFound` when a bare name is in none
    ///   of the trusted directories.
    static func resolveExecutable(
        _ executable: String, trustedDirectories: [URL]
    ) throws -> URL {
        if executable.hasPrefix("/") {
            return URL(fileURLWithPath: executable)
        }
        let fileManager = FileManager.default
        for directory in trustedDirectories {
            let candidate = directory.appendingPathComponent(executable)
            var isDirectory: ObjCBool = false
            guard fileManager.fileExists(atPath: candidate.path, isDirectory: &isDirectory),
                  !isDirectory.boolValue,
                  fileManager.isExecutableFile(atPath: candidate.path)
            else {
                continue
            }
            return candidate
        }
        throw ServiceRunnerError.executableNotFound(executable)
    }

    /// The default trusted resolution directories, app bundle first.
    ///
    /// Bundled helpers ship inside the signed app once packaging lands, so the
    /// bundle's executable and resource directories take precedence over the standard
    /// system and package-manager locations that host Ollama today.
    public static var defaultTrustedDirectories: [URL] {
        var directories: [URL] = [
            Bundle.main.bundleURL.appendingPathComponent("Contents/MacOS"),
        ]
        if let resourceURL = Bundle.main.resourceURL {
            directories.append(resourceURL)
        }
        for path in ["/opt/homebrew/bin", "/usr/local/bin", "/usr/bin", "/bin", "/usr/sbin", "/sbin"] {
            directories.append(URL(fileURLWithPath: path))
        }
        return directories
    }
}
