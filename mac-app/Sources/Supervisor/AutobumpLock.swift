// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

import Darwin
import Foundation
import os

/// Reads the engine autobump's lock files so the supervisor can stand back from Ollama.
///
/// `sotto-autobump` (server/orchestrator, `eval/autobump/lock.py`) keeps two lock files in its
/// state directory, `<XDG_STATE_HOME or ~/.local/state>/sotto-autobump/`: `run.lock` (the weekly
/// run, covering the measurement window that stops the live Ollama agent) and `switch.lock`
/// (the switcher, which kickstarts it). Each is one JSON object with the owner `pid`, a
/// `start_time`, a `phase` and a hard `deadline` (ISO 8601 with an offset). `state.py`'s
/// `default_state_dir` names the directory. Keep the names and format in step with those files.
///
/// A lock is held while its owner pid is alive, the pid's real start time matches the recorded
/// `start_time` (so a recycled pid reads as stale, as in `lock.py`), and the deadline has not
/// passed. Unlike autobump's own check, a file that cannot be parsed or read is not held, and
/// neither is one whose deadline is more than `maxTrustedDeadline` away, so a damaged or
/// hand-edited lock can never freeze the supervisor (autobump's `recover` repairs it).
public struct AutobumpLock: Sendable {
    /// The lock file names autobump uses.
    public static let fileNames = ["run.lock", "switch.lock"]
    /// The state directory name autobump uses under the XDG state home.
    public static let directoryName = "sotto-autobump"

    /// The furthest deadline the reader trusts. This matches `lock.py`'s `CORRUPT_STALE_AFTER`
    /// (24 hours), which is longer than any run (the window is 6.5 hours).
    public static let maxTrustedDeadline: TimeInterval = 24 * 3600

    private let stateDirectory: URL
    private let now: @Sendable () -> Date
    private let isProcessAlive: @Sendable (Int32) -> Bool
    private let processStartTime: @Sendable (Int32) -> String?
    private let log: @Sendable (String) -> Void

    /// Creates a lock reader.
    ///
    /// - Parameters:
    ///   - stateDirectory: The autobump state directory.
    ///   - now: The clock.
    ///   - isProcessAlive: Whether a pid exists. Defaults to `kill(pid, 0)`.
    ///   - processStartTime: A pid's start time as epoch seconds in text, or nil when unknown.
    ///     Defaults to the kernel's `pbi_start_tvsec`, which is what `lock.py` records.
    ///   - log: Receives one line for a lock file that cannot be read or parsed.
    public init(
        stateDirectory: URL = AutobumpLock.defaultStateDirectory(),
        now: @escaping @Sendable () -> Date = { Date() },
        isProcessAlive: @escaping @Sendable (Int32) -> Bool = AutobumpLock.processExists,
        processStartTime: @escaping @Sendable (Int32) -> String? = AutobumpLock.kernelStartTime,
        log: @escaping @Sendable (String) -> Void = AutobumpLock.systemLog
    ) {
        self.stateDirectory = stateDirectory
        self.now = now
        self.isProcessAlive = isProcessAlive
        self.processStartTime = processStartTime
        self.log = log
    }

    /// The directory autobump uses: `$XDG_STATE_HOME/sotto-autobump`, else
    /// `~/.local/state/sotto-autobump`.
    public static func defaultStateDirectory(
        environment: [String: String] = ProcessInfo.processInfo.environment,
        home: URL = FileManager.default.homeDirectoryForCurrentUser
    ) -> URL {
        let base: URL = if let xdg = environment["XDG_STATE_HOME"], !xdg.isEmpty {
            URL(fileURLWithPath: xdg)
        } else {
            home.appendingPathComponent(".local/state")
        }
        return base.appendingPathComponent(directoryName)
    }

    /// Whether any autobump lock is live.
    public func isHeld() -> Bool {
        Self.fileNames.contains { isLive($0) }
    }

    private func isLive(_ name: String) -> Bool {
        let url = stateDirectory.appendingPathComponent(name)
        guard FileManager.default.fileExists(atPath: url.path) else {
            return false
        }
        guard let data = try? Data(contentsOf: url) else {
            log("cannot read \(name); treating it as not held")
            return false
        }
        guard let object = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
              let pid = object["pid"] as? Int, pid > 0, pid <= Int(Int32.max),
              let text = object["deadline"] as? String,
              let deadline = Self.parse(text)
        else {
            log("\(name) is malformed; treating it as not held")
            return false
        }
        let current = now()
        guard isProcessAlive(Int32(pid)), current <= deadline,
              deadline.timeIntervalSince(current) <= Self.maxTrustedDeadline
        else {
            return false
        }
        // A recorded start time that differs from the pid's real one means the pid was reused.
        // An unknown time on either side is never judged a mismatch (as in `lock.py`).
        // `lock.py` records raw `ps` text when it cannot parse it; only a plain integer of epoch
        // seconds is comparable, anything else counts as unknown.
        let recorded = (object["start_time"] as? String).flatMap { Int($0) == nil ? nil : $0 }
        let actual = processStartTime(Int32(pid))
        if let recorded, let actual, recorded != actual {
            return false
        }
        return true
    }

    private static func parse(_ text: String) -> Date? {
        let plain = ISO8601DateFormatter()
        if let date = plain.date(from: text) {
            return date
        }
        let fractional = ISO8601DateFormatter()
        fractional.formatOptions = [.withInternetDateTime, .withFractionalSeconds]
        if let date = fractional.date(from: text) {
            return date
        }
        // Python writes six fractional digits; trim to the three the formatter reads.
        guard let dot = text.firstIndex(of: "."),
              let zone = text[dot...].firstIndex(where: { $0 == "+" || $0 == "-" || $0 == "Z" })
        else {
            return nil
        }
        let digits = text[text.index(after: dot) ..< zone].prefix(3)
        return fractional.date(from: String(text[..<dot]) + "." + digits + String(text[zone...]))
    }

    /// `kill(pid, 0)`: a process owned by another user still counts as alive.
    @Sendable
    public static func processExists(_ pid: Int32) -> Bool {
        if pid <= 0 {
            return false
        }
        return kill(pid, 0) == 0 || errno == EPERM
    }

    /// The pid's start time in epoch seconds (text), read from the kernel; nil when unreadable.
    @Sendable
    public static func kernelStartTime(_ pid: Int32) -> String? {
        kernelBSDInfo(pid).map { String($0.pbi_start_tvsec) }
    }

    /// The kernel's BSD info for a pid (start time among it); nil when unreadable. Shared with
    /// `LibprocSampler.startDate`.
    static func kernelBSDInfo(_ pid: Int32) -> proc_bsdinfo? {
        var info = proc_bsdinfo()
        let size = Int32(MemoryLayout<proc_bsdinfo>.size)
        guard proc_pidinfo(pid, PROC_PIDTBSDINFO, 0, &info, size) == size else {
            return nil
        }
        return info
    }

    /// Writes a lock problem to the unified log.
    @Sendable
    public static func systemLog(_ line: String) {
        Logger(subsystem: "com.doyled-it.sotto", category: "autobump-lock")
            .warning("\(line, privacy: .public)")
    }
}
