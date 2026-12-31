// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

import Foundation

/// The launchctl operations the launchd runner needs, behind a seam so the runner is
/// testable without touching the real service-management database.
public protocol LaunchctlControl: Sendable {
    /// Loads the agent at `plistPath` into the user's GUI domain and enables it.
    func bootstrap(plistPath: String, label: String) throws
    /// Unloads the agent, tolerating a label that is not currently loaded.
    func bootout(label: String)
    /// The running pid for `label`, or nil when the agent is loaded-but-not-running or
    /// not loaded at all.
    func pid(label: String) -> Int32?
    /// Whether launchd knows the label (loaded), running or not. A loaded agent with no pid is
    /// starting: the login domain is on-demand-only, so a spawn can trail the bootstrap.
    func isLoaded(label: String) -> Bool
}

/// An error rendering or loading a launchd agent.
public enum LaunchdRunnerError: Error, Equatable {
    /// `launchctl bootstrap` exited non-zero; the string carries stderr for logs.
    case bootstrapFailed(String)
    /// The rendered plist could not be written to the LaunchAgents directory.
    case plistWriteFailed(String)
    /// The previous instance of the agent was still running after `bootout` and the wait ran out.
    case previousInstanceDidNotExit(label: String)
}

/// A running service backed by a launchd agent rather than a child process.
///
/// launchd owns the process lifecycle: `RunAtLoad` starts it, `KeepAlive` restarts it
/// on crash, and both survive the mac-app quitting. This handle only reads liveness
/// (the agent's pid) and tears the agent down on `terminate`, so the durability lives in
/// launchd while the app stays the controller and status surface.
final class LaunchdRunningService: RunningService, @unchecked Sendable {
    private let label: String
    private let control: LaunchctlControl

    init(label: String, control: LaunchctlControl) {
        self.label = label
        self.control = control
    }

    var isRunning: Bool {
        control.pid(label: label) != nil
    }

    var isLoaded: Bool {
        control.isLoaded(label: label)
    }

    /// The agent outlives the app, and launchd (not the supervisor) restarts it.
    var isDurable: Bool {
        true
    }

    var processIdentifier: Int32 {
        // -1 when launchd reports no running pid; the sampler renders that as "--"
        // rather than sampling a bogus process.
        control.pid(label: label) ?? -1
    }

    func terminate() {
        // A full bootout, so `KeepAlive` does not relaunch it: a stop must stay stopped.
        control.bootout(label: label)
    }
}

/// A `ServiceRunner` that manages each service as a durable launchd LaunchAgent.
///
/// `launch` renders the spec into a LaunchAgent plist (in the user's `LaunchAgents`
/// directory), boots out any stale copy, and bootstraps the fresh one into the GUI
/// domain. Because the agent carries `RunAtLoad` + `KeepAlive`, the service then starts
/// at login and restarts on crash independently of the mac-app; the app is its
/// installer, controller, and status surface, not its parent process. This is the
/// "app manages launchd" posture: durable like the ops kit, driven from the app UI.
///
/// The executable is resolved to an absolute path inside the same trusted directories
/// the process runner uses (never `PATH`), so the plist launches exactly the file the
/// app trusts.
public struct LaunchdServiceRunner: ServiceRunner {
    private let trustedDirectories: [URL]
    private let launchAgentsDirectory: URL
    private let logDirectory: URL
    private let control: LaunchctlControl
    private let sleep: @Sendable (TimeInterval) -> Void
    private let buildIdentity: String?

    /// Creates a launchd runner.
    ///
    /// - Parameters:
    ///   - trustedDirectories: Directories searched to resolve a bare executable name.
    ///     Defaults to the process runner's trusted list (app bundle first).
    ///   - launchAgentsDirectory: Where rendered plists are written. Defaults to
    ///     `~/Library/LaunchAgents`.
    ///   - logDirectory: Where each service's stdout/stderr is written. Defaults to
    ///     `~/Library/Logs/SOTTO`.
    ///   - control: The launchctl seam. Defaults to the real system launchctl.
    ///   - buildIdentity: The app's version and build, folded into the plist's executable stamp so an
    ///     app update restarts a running agent instead of adopting it. Defaults to none.
    public init(
        trustedDirectories: [URL] = ProcessServiceRunner.defaultTrustedDirectories,
        launchAgentsDirectory: URL = LaunchdServiceRunner.defaultLaunchAgentsDirectory,
        logDirectory: URL = LaunchdServiceRunner.defaultLogDirectory,
        control: LaunchctlControl = SystemLaunchctl(),
        sleep: @escaping @Sendable (TimeInterval) -> Void = { Thread.sleep(forTimeInterval: $0) },
        buildIdentity: String? = nil
    ) {
        self.sleep = sleep
        self.buildIdentity = buildIdentity
        self.trustedDirectories = trustedDirectories
        self.launchAgentsDirectory = launchAgentsDirectory
        self.logDirectory = logDirectory
        self.control = control
    }

    /// Serializes launches: a second launch of a label waits for the first one's bootout, wait and
    /// bootstrap to finish, so two never interleave on one agent.
    private static let launchQueue = DispatchQueue(label: "com.doyled-it.sotto.launchd-runner")

    /// Runs the blocking launch on `launchQueue`, so the caller (the supervisor actor) is suspended,
    /// not blocked, while the old agent exits.
    public func launch(_ spec: ServiceSpec) async throws -> RunningService {
        try await withCheckedThrowingContinuation { continuation in
            Self.launchQueue.async {
                continuation.resume(with: Result { try launchBlocking(spec) })
            }
        }
    }

    /// Takes over an agent that is already running with exactly the plist `launch` would write.
    ///
    /// Runs on `launchQueue`, so it never interleaves with a launch, and writes nothing: no
    /// directory, no plist, no bootout, no bootstrap. Returns nil when the plist is missing,
    /// differs (including the executable stamp, so an app update restarts instead of fronting a
    /// stale binary), or the agent has no pid yet.
    public func adopt(_ spec: ServiceSpec) async -> RunningService? {
        await withCheckedContinuation { continuation in
            Self.launchQueue.async {
                continuation.resume(returning: adoptBlocking(spec))
            }
        }
    }

    private func adoptBlocking(_ spec: ServiceSpec) -> RunningService? {
        guard let prepared = try? prepare(spec),
              let onDisk = try? Data(contentsOf: prepared.plistURL),
              let diskPlist = try? PropertyListSerialization.propertyList(from: onDisk, format: nil),
              let wantedPlist = try? PropertyListSerialization.propertyList(from: prepared.plistData, format: nil),
              (diskPlist as? NSDictionary)?.isEqual(wantedPlist as? NSDictionary) == true,
              control.pid(label: prepared.label) != nil
        else {
            return nil
        }
        return LaunchdRunningService(label: prepared.label, control: control)
    }

    /// Everything `launch` and `adopt` share: the resolved executable, label, rendered plist and
    /// where it lives. One function, so the two can never disagree about what a launch would write.
    private struct Prepared {
        let label: String
        let plistData: Data
        let plistURL: URL
    }

    private func prepare(_ spec: ServiceSpec) throws -> Prepared {
        let executableURL = try ProcessServiceRunner.resolveExecutable(
            spec.executable, trustedDirectories: trustedDirectories
        )
        let label = Self.label(for: spec.service)

        var environment = spec.environment
        // Pin the agent's PATH to the trusted list so anything it spawns cannot be
        // hijacked via an inherited, possibly user-writable, PATH entry, matching the
        // process runner's hardening.
        environment["PATH"] = trustedDirectories.map(\.path).joined(separator: ":")

        let outPath = logDirectory.appendingPathComponent("\(spec.service.rawValue).out.log").path
        let errPath = logDirectory.appendingPathComponent("\(spec.service.rawValue).err.log").path

        let plistData = try Self.renderPlist(
            label: label,
            executablePath: executableURL.path,
            arguments: spec.arguments,
            environment: environment,
            logPaths: (out: outPath, err: errPath),
            executableStamp: executableStamp(for: executableURL)
        )
        return Prepared(
            label: label,
            plistData: plistData,
            plistURL: launchAgentsDirectory.appendingPathComponent("\(label).plist")
        )
    }

    /// Identifies the executable file (modification time in whole seconds, size), a PyInstaller onedir's
    /// `_internal` payload when one sits beside it, and the app build.
    private func executableStamp(for url: URL) -> String? {
        var parts: [String] = []
        if let attributes = try? FileManager.default.attributesOfItem(atPath: url.path) {
            let mtime = (attributes[.modificationDate] as? Date).map { Int($0.timeIntervalSince1970) } ?? 0
            let size = (attributes[.size] as? NSNumber)?.int64Value ?? 0
            parts.append("\(mtime):\(size)")
        }
        if let payload = Self.onedirPayloadStamp(besides: url) {
            parts.append(payload)
        }
        if let buildIdentity {
            parts.append(buildIdentity)
        }
        return parts.isEmpty ? nil : parts.joined(separator: "|")
    }

    /// The newest modification time and the entry count of the top level of `_internal` next to a
    /// onedir launcher, or nil when there is none. A rebuild rewrites those entries, while the small
    /// launcher can come out the same size in the same second. Shallow on purpose: this runs on every
    /// monitor tick for a stopped service, and the top level is enough to see a rebuild.
    private static func onedirPayloadStamp(besides executable: URL) -> String? {
        let directory = executable.deletingLastPathComponent().appendingPathComponent("_internal", isDirectory: true)
        guard let entries = try? FileManager.default.contentsOfDirectory(
            at: directory, includingPropertiesForKeys: [.contentModificationDateKey]
        ) else {
            return nil
        }
        let newest = entries.compactMap {
            try? $0.resourceValues(forKeys: [.contentModificationDateKey]).contentModificationDate
        }.max()
        return "\(entries.count):\(Int(newest?.timeIntervalSince1970 ?? 0))"
    }

    private func launchBlocking(_ spec: ServiceSpec) throws -> RunningService {
        let prepared = try prepare(spec)
        let label = prepared.label

        do {
            try FileManager.default.createDirectory(at: launchAgentsDirectory, withIntermediateDirectories: true)
            try FileManager.default.createDirectory(at: logDirectory, withIntermediateDirectories: true)
        } catch {
            throw LaunchdRunnerError.plistWriteFailed(error.localizedDescription)
        }

        do {
            try prepared.plistData.write(to: prepared.plistURL, options: .atomic)
        } catch {
            throw LaunchdRunnerError.plistWriteFailed(error.localizedDescription)
        }

        // Reload cleanly: drop any stale instance first (ignored if absent), then load. `bootout`
        // returns as soon as the agent is signalled, not when it has exited, and a `bootstrap`
        // while the old process is still shutting down fails (exit 5). A service that survived an
        // app quit is exactly this case, so wait for the old process to go before loading. A
        // bootstrap that still fails is retried a few times (the exit can trail the pid clearing).
        control.bootout(label: label)
        try waitForExit(label: label)
        var attempt = 1
        while true {
            do {
                try control.bootstrap(plistPath: prepared.plistURL.path, label: label)
                break
            } catch let error as LaunchdRunnerError {
                guard case .bootstrapFailed = error, attempt < Self.bootstrapAttempts else {
                    throw error
                }
                attempt += 1
                sleep(Self.bootstrapRetryInterval)
                control.bootout(label: label)
                try waitForExit(label: label)
            }
        }

        return LaunchdRunningService(label: label, control: control)
    }

    /// Blocks until `label` has no running pid, polling every `exitPollInterval`.
    ///
    /// A well-behaved service exits within a second or two of SIGTERM, and launchd kills a stuck one
    /// after its 20 s exit timeout, so `exitWait` outlasts that.
    private func waitForExit(label: String) throws {
        var waited: TimeInterval = 0
        while control.pid(label: label) != nil {
            guard waited < Self.exitWait else {
                throw LaunchdRunnerError.previousInstanceDidNotExit(label: label)
            }
            sleep(Self.exitPollInterval)
            waited += Self.exitPollInterval
        }
    }

    /// How often `waitForExit` re-reads the agent's pid.
    static let exitPollInterval: TimeInterval = 0.1
    /// How long `waitForExit` waits for a booted-out agent to exit.
    static let exitWait: TimeInterval = 30
    /// Total `bootstrap` attempts per launch (the first plus retries after exit 5).
    static let bootstrapAttempts = 5
    /// Pause before each bootstrap retry.
    static let bootstrapRetryInterval: TimeInterval = 1.0

    /// Deletes a service's LaunchAgent plist, so an opt-in service that was switched off does
    /// not come back at the next login. Stopping alone only boots the agent out.
    ///
    /// - Parameters:
    ///   - service: The service whose plist to delete.
    ///   - directory: The LaunchAgents directory. Defaults to `~/Library/LaunchAgents`.
    public static func removeAgentPlist(
        for service: ManagedService,
        in directory: URL = LaunchdServiceRunner.defaultLaunchAgentsDirectory
    ) {
        let plist = directory.appendingPathComponent("\(label(for: service)).plist")
        try? FileManager.default.removeItem(at: plist)
    }

    /// The launchd label for a service, e.g. `com.doyled-it.sotto.orchestrator`.
    public static func label(for service: ManagedService) -> String {
        "com.doyled-it.sotto.\(service.rawValue)"
    }

    /// Render a LaunchAgent plist as XML data. Pure, so it is unit-testable.
    ///
    /// The agent is `RunAtLoad` + `KeepAlive` with a 10 s throttle, the same durable
    /// posture as the committed ops-kit templates.
    static func renderPlist(
        label: String,
        executablePath: String,
        arguments: [String],
        environment: [String: String],
        logPaths: (out: String, err: String),
        executableStamp: String? = nil
    ) throws -> Data {
        var plist: [String: Any] = [
            "Label": label,
            "ProgramArguments": [executablePath] + arguments,
            "RunAtLoad": true,
            "KeepAlive": true,
            "ThrottleInterval": 10,
            "EnvironmentVariables": environment,
            "StandardOutPath": logPaths.out,
            "StandardErrorPath": logPaths.err,
        ]
        // launchd ignores unknown keys. The stamp makes an updated binary at the same path read as
        // a different plist, so it is restarted rather than adopted.
        if let executableStamp {
            plist["SottoExecutableStamp"] = executableStamp
        }
        return try PropertyListSerialization.data(fromPropertyList: plist, format: .xml, options: 0)
    }

    /// The default LaunchAgents directory, `~/Library/LaunchAgents`.
    public static var defaultLaunchAgentsDirectory: URL {
        FileManager.default.homeDirectoryForCurrentUser
            .appendingPathComponent("Library/LaunchAgents", isDirectory: true)
    }

    /// The default log directory, `~/Library/Logs/SOTTO`.
    public static var defaultLogDirectory: URL {
        FileManager.default.homeDirectoryForCurrentUser
            .appendingPathComponent("Library/Logs/SOTTO", isDirectory: true)
    }
}

/// The real launchctl, driving the user's GUI domain via the `launchctl` binary.
public struct SystemLaunchctl: LaunchctlControl {
    private var domain: String {
        "gui/\(getuid())"
    }

    /// Runs one `launchctl` invocation. A seam so the failure handling is testable.
    typealias Execute = @Sendable ([String]) -> LaunchctlResult
    private let execute: Execute

    public init() {
        execute = Self.run
    }

    init(execute: @escaping Execute) {
        self.execute = execute
    }

    public func bootstrap(plistPath: String, label: String) throws {
        let result = execute(["bootstrap", domain, plistPath])
        // Every refusal is a failure. launchctl reports a duplicate load and a load over a
        // still-exiting agent alike as exit 5 "Input/output error" (never "already"), and either
        // way a pid read afterwards belongs to the old process, so it proves nothing.
        if result.status != 0 {
            throw LaunchdRunnerError.bootstrapFailed(result.stderr.isEmpty ? "exit \(result.status)" : result.stderr)
        }
        _ = execute(["enable", "\(domain)/\(label)"])
    }

    public func bootout(label: String) {
        _ = execute(["bootout", "\(domain)/\(label)"])
    }

    public func isLoaded(label: String) -> Bool {
        execute(["print", "\(domain)/\(label)"]).status == 0
    }

    public func pid(label: String) -> Int32? {
        let result = execute(["print", "\(domain)/\(label)"])
        guard result.status == 0 else { return nil }
        // `launchctl print` emits a line like `\tpid = 12345`. A loaded-but-not-running
        // agent omits it, which is exactly the nil (stopped) case.
        for line in result.stdout.split(separator: "\n") {
            let trimmed = line.trimmingCharacters(in: .whitespaces)
            if trimmed.hasPrefix("pid = "), let value = Int32(trimmed.dropFirst("pid = ".count)) {
                return value
            }
        }
        return nil
    }

    private static func run(_ arguments: [String]) -> LaunchctlResult {
        let process = Process()
        process.executableURL = URL(fileURLWithPath: "/bin/launchctl")
        process.arguments = arguments
        let out = Pipe()
        let err = Pipe()
        process.standardOutput = out
        process.standardError = err
        do {
            try process.run()
        } catch {
            return LaunchctlResult(status: -1, stdout: "", stderr: error.localizedDescription)
        }
        let outData = out.fileHandleForReading.readDataToEndOfFile()
        let errData = err.fileHandleForReading.readDataToEndOfFile()
        process.waitUntilExit()
        return LaunchctlResult(
            status: process.terminationStatus,
            stdout: String(bytes: outData, encoding: .utf8) ?? "",
            stderr: String(bytes: errData, encoding: .utf8) ?? ""
        )
    }
}

/// The outcome of one `launchctl` invocation.
struct LaunchctlResult: Sendable {
    let status: Int32
    let stdout: String
    let stderr: String
}
