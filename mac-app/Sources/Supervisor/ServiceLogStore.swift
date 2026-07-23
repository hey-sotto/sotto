// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import Foundation

/// The supervisor's log buffer: a bounded, per-service ring of recent output, written
/// through to a rotating file as it arrives.
///
/// Two readers with very different needs meet here. The viewer wants the last few
/// thousand lines, instantly, in memory. An operator filing a bug wants the whole run,
/// which only a file can hold. So every line lands in both, and neither is derived from
/// the other: clearing the viewer does not delete the file, and rotating the file does
/// not disturb the viewer.
///
/// It is a lock-guarded class rather than an actor because `ServiceLogSink.append` is
/// called from Dispatch's pipe read handlers. An actor would make that call async, and
/// the hop would let two chunks of the same stream land out of order, which is exactly
/// the property a log must not lose.
public final class ServiceLogStore: ServiceLogSink, ServiceLogReading, @unchecked Sendable {
    private let lock = NSLock()
    private let capacity: Int
    private let writer: ServiceLogWriter?
    private let now: @Sendable () -> Date

    private var buffers: [ManagedService: [ServiceLogLine]] = [:]
    private var nextSequence = 0

    /// Creates a log store.
    ///
    /// - Parameters:
    ///   - capacity: How many lines to retain per service. Older lines are dropped.
    ///     Defaults to 2000, which is a few screens of scrollback per service and a
    ///     bounded amount of memory for a process that runs for weeks.
    ///   - writer: Where to persist each line, or nil to keep the buffer in memory only
    ///     (what the unit gate wants). Defaults to nil.
    ///   - now: The clock, injectable so timestamps are assertable.
    public init(
        capacity: Int = 2000,
        writer: ServiceLogWriter? = nil,
        now: @escaping @Sendable () -> Date = { Date() }
    ) {
        self.capacity = max(1, capacity)
        self.writer = writer
        self.now = now
    }

    public func append(service: ManagedService, stream: ServiceLogStream, text: String) {
        lock.lock()
        defer { lock.unlock() }
        let line = ServiceLogLine(
            id: nextSequence,
            service: service,
            stream: stream,
            timestamp: now(),
            text: text
        )
        nextSequence += 1
        // `removeValue` first so the array is uniquely referenced while it is mutated.
        // Reading it out with the dictionary still holding it would copy-on-write the
        // whole ring on every single line, on the pipe read queue.
        var buffer = buffers.removeValue(forKey: service) ?? []
        buffer.append(line)
        if buffer.count > capacity {
            buffer.removeFirst(buffer.count - capacity)
        }
        buffers[service] = buffer
        // Persisted while still holding the lock. Handing the writer a line outside it
        // would let two streams of the same child (read on separate queues) reach the
        // file in the opposite order to the sequence numbers they were given, which puts
        // the effect above the cause in the one artifact an operator reads causally.
        writer?.write(Self.format(line), for: service)
    }

    public func lines(for service: ManagedService) -> [ServiceLogLine] {
        lock.lock()
        defer { lock.unlock() }
        return buffers[service] ?? []
    }

    public func clear(_ service: ManagedService) {
        lock.lock()
        defer { lock.unlock() }
        buffers[service] = []
    }

    public func exportText(for service: ManagedService) -> String {
        let captured = lines(for: service)
        guard !captured.isEmpty else {
            return ""
        }
        return captured.map(Self.format).joined(separator: "\n") + "\n"
    }

    /// Renders one line the way it is persisted and exported.
    ///
    /// `<ISO-8601 UTC with milliseconds> [<stream>] <text>`, which greps cleanly and
    /// sorts lexicographically in timestamp order.
    ///
    /// - Parameter line: The line to render.
    /// - Returns: The formatted line, without a trailing newline.
    public static func format(_ line: ServiceLogLine) -> String {
        "\(timestamp(line.timestamp)) [\(line.stream.rawValue)] \(line.text)"
    }

    /// Formats an instant as ISO-8601 UTC with milliseconds.
    ///
    /// `Date.ISO8601FormatStyle` is a value type, so this is safe to call from whichever
    /// pipe queue a line arrived on. The trailing `Z` is appended rather than configured:
    /// the composed style below renders the fractional seconds but drops the zone
    /// designator, and the style is pinned to GMT, so the zone is never in question.
    ///
    /// - Parameter date: The instant to render.
    /// - Returns: For example `2026-07-23T05:00:51.250Z`.
    public static func timestamp(_ date: Date) -> String {
        let style = Date.ISO8601FormatStyle(timeZone: .gmt)
            .year().month().day()
            .dateTimeSeparator(.standard)
            .time(includingFractionalSeconds: true)
        return date.formatted(style) + "Z"
    }
}

/// Persists each service's output to `<directory>/<service>.log`, keeping one previous
/// generation.
///
/// Rotation is deliberately shallow: one live file and one `.1.log` behind it, capped by
/// bytes. These are diagnostic logs for a home appliance, not an audit trail (the audit
/// log is the orchestrator's, and it is a different contract), so unbounded history would
/// only be a disk-fill risk on a box the user cannot easily babysit.
///
/// Every failure path is silent. A supervisor that crashed because it could not write a
/// log file would be strictly worse than one that lost the log.
public final class RotatingFileLogWriter: ServiceLogWriter, @unchecked Sendable {
    private let lock = NSLock()
    private let directory: URL
    private let byteLimit: Int

    private var handles: [ManagedService: FileHandle] = [:]
    private var sizes: [ManagedService: Int] = [:]

    /// Creates a rotating writer.
    ///
    /// - Parameters:
    ///   - directory: Where the per-service files live. Defaults to
    ///     `~/Library/Logs/SOTTO`, the standard place Console.app and a bug reporter both
    ///     already look.
    ///   - byteLimit: The size at which the live file rolls over. Defaults to 1 MiB.
    public init(
        directory: URL = RotatingFileLogWriter.defaultDirectory,
        byteLimit: Int = 1 << 20
    ) {
        self.directory = directory
        self.byteLimit = max(1, byteLimit)
    }

    deinit {
        for handle in handles.values {
            try? handle.close()
        }
    }

    /// The default log directory, `~/Library/Logs/SOTTO`.
    public static var defaultDirectory: URL {
        FileManager.default.homeDirectoryForCurrentUser
            .appendingPathComponent("Library/Logs/SOTTO", isDirectory: true)
    }

    /// The live log file for a service.
    ///
    /// - Parameter service: The service to locate.
    public func fileURL(for service: ManagedService) -> URL {
        directory.appendingPathComponent("\(service.rawValue).log")
    }

    /// The one retained previous generation for a service.
    ///
    /// - Parameter service: The service to locate.
    public func previousFileURL(for service: ManagedService) -> URL {
        directory.appendingPathComponent("\(service.rawValue).1.log")
    }

    public func write(_ line: String, for service: ManagedService) {
        let data = Data((line + "\n").utf8)
        lock.lock()
        defer { lock.unlock() }
        // Open first so the size is known (a relaunch inherits whatever the last run
        // left), then roll over before writing rather than after. Rotating afterwards
        // would leave the live path missing until the next line arrived, and a viewer or
        // a bug reporter looking right then would see nothing at all.
        guard handle(for: service) != nil else {
            return
        }
        if sizes[service, default: 0] >= byteLimit {
            rotate(service)
        }
        guard let handle = handle(for: service) else {
            return
        }
        do {
            try handle.write(contentsOf: data)
        } catch {
            return
        }
        sizes[service] = (sizes[service] ?? 0) + data.count
    }

    // MARK: - Internals

    /// The open handle for a service, opening (and creating) the file on first use.
    private func handle(for service: ManagedService) -> FileHandle? {
        if let existing = handles[service] {
            return existing
        }
        let fileManager = FileManager.default
        let url = fileURL(for: service)
        do {
            try fileManager.createDirectory(at: directory, withIntermediateDirectories: true)
        } catch {
            return nil
        }
        if !fileManager.fileExists(atPath: url.path) {
            fileManager.createFile(atPath: url.path, contents: nil)
        }
        guard let opened = try? FileHandle(forWritingTo: url) else {
            return nil
        }
        // Append rather than overwrite: a relaunched app continues the same file, so the
        // log survives a supervisor restart the way an operator expects.
        let end = (try? opened.seekToEnd()) ?? 0
        handles[service] = opened
        sizes[service] = Int(end)
        return opened
    }

    /// Rolls the live file into the single previous generation and starts a fresh one.
    private func rotate(_ service: ManagedService) {
        let fileManager = FileManager.default
        try? handles[service]?.close()
        handles[service] = nil
        sizes[service] = nil
        let live = fileURL(for: service)
        let previous = previousFileURL(for: service)
        try? fileManager.removeItem(at: previous)
        try? fileManager.moveItem(at: live, to: previous)
    }
}
