// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

import Foundation

/// One entry of an archive listing.
struct ArchiveEntry: Equatable {
    /// What an entry links to, if it is a link.
    enum Link: Equatable {
        /// A symbolic link; the target resolves against the entry's own folder.
        case symbolic(String)
        /// A hard link; the target is an archive path.
        case hard(String)
    }

    let path: String
    var link: Link?

    init(path: String, link: Link? = nil) {
        self.path = path
        self.link = link
    }
}

/// Refuses archive entries that could land outside the staging folder.
///
/// The rule is strict so it needs no path resolution: an absolute path or a `..` component is
/// refused anywhere, a symlink whose target is absolute or has a `..` component is refused, and
/// no entry may pass through a symlink of the archive (so a chain of links cannot be walked out
/// of staging). The target rule (no absolute path, no `..`) is the real containment guarantee,
/// since every link then stays inside staging; the write-through rule is extra. It ignores `.`
/// components and letter case (APFS is case-insensitive). The model archive holds plain files,
/// and the pinned SHA-256 fixes its content, so an archive that needs more is not the pinned one.
///
/// This is defense in depth. The hash is the trust anchor: the archive was already proven to be
/// the known upstream file before this runs, and `tar` has its own secure defaults.
enum ArchiveEntryGuard {
    static func validate(_ entries: [ArchiveEntry]) throws {
        var symlinks: [[String]] = []
        for entry in entries {
            guard !entry.path.hasPrefix("/"), !components(entry.path).contains("..") else {
                throw RecognizerInstallError.extractFailed
            }
            switch entry.link {
            case nil:
                break
            case let .symbolic(target), let .hard(target):
                guard !target.hasPrefix("/"), !components(target).contains("..") else {
                    throw RecognizerInstallError.extractFailed
                }
                if case .symbolic = entry.link {
                    symlinks.append(components(entry.path).map { $0.lowercased() })
                }
            }
        }
        // Checked against every symlink, whatever the order, so no entry can sit behind one.
        for entry in entries {
            let folded = components(entry.path).map { $0.lowercased() }
            for link in symlinks where folded.count > link.count && Array(folded.prefix(link.count)) == link {
                throw RecognizerInstallError.extractFailed
            }
        }
    }

    /// Parses `tar -tv` output (bsdtar: `... <date> <name>`, `<name> -> <target>`,
    /// `<name> link to <target>`). A line it cannot read is refused, so the guard fails closed.
    static func parse(verboseListing listing: String) throws -> [ArchiveEntry] {
        let pattern = #"^(\S)\S*\s+\d+\s+\S+\s+\S+\s+\d+\s+\w+\s+\d+\s+\S+\s(.*)$"#
        let regex = try NSRegularExpression(pattern: pattern)
        var entries: [ArchiveEntry] = []
        for line in listing.split(separator: "\n", omittingEmptySubsequences: true) {
            let text = String(line)
            let range = NSRange(text.startIndex..., in: text)
            guard let match = regex.firstMatch(in: text, range: range),
                  let kindRange = Range(match.range(at: 1), in: text),
                  let restRange = Range(match.range(at: 2), in: text)
            else { throw RecognizerInstallError.extractFailed }
            let rest = String(text[restRange])
            switch text[kindRange] {
            case "l":
                guard let split = rest.range(of: " -> ") else { throw RecognizerInstallError.extractFailed }
                entries.append(ArchiveEntry(
                    path: String(rest[..<split.lowerBound]), link: .symbolic(String(rest[split.upperBound...]))
                ))
            case "h":
                guard let split = rest.range(of: " link to ") else { throw RecognizerInstallError.extractFailed }
                entries.append(ArchiveEntry(
                    path: String(rest[..<split.lowerBound]), link: .hard(String(rest[split.upperBound...]))
                ))
            default:
                entries.append(ArchiveEntry(path: rest))
            }
        }
        return entries
    }

    private static func components(_ path: String) -> [String] {
        path.split(separator: "/", omittingEmptySubsequences: true).map(String.init).filter { $0 != "." }
    }
}

/// Unpacks with the system `tar`, which reads bzip2. It lists the entries first and refuses a
/// hostile one (see `ArchiveEntryGuard`) before anything is written. Cancelling the task
/// terminates the running `tar`, so a cancel does not wait for the unpack to finish.
public struct TarArchiveExtractor: ArchiveExtracting {
    private let executable: URL

    /// Creates the extractor.
    ///
    /// - Parameter executable: The `tar` to run. Defaults to the system one.
    public init(executable: URL = URL(fileURLWithPath: "/usr/bin/tar")) {
        self.executable = executable
    }

    public func extract(archive: URL, into directory: URL) async throws {
        let listing = try await run(["-tvjf", archive.path], capture: true)
        try ArchiveEntryGuard.validate(ArchiveEntryGuard.parse(verboseListing: listing))
        _ = try await run(["-xjf", archive.path, "-C", directory.path], capture: false)
    }

    private func run(_ arguments: [String], capture: Bool) async throws -> String {
        let process = Process()
        process.executableURL = executable
        process.arguments = arguments
        let pipe = Pipe()
        process.standardOutput = capture ? pipe : FileHandle.nullDevice
        process.standardError = FileHandle.nullDevice
        let running = RunningProcess(process)
        return try await withTaskCancellationHandler {
            try await withCheckedThrowingContinuation { continuation in
                // The wait blocks, so it runs off the cooperative pool.
                DispatchQueue.global(qos: .userInitiated).async {
                    do {
                        try running.start()
                        // Read before waiting: a large listing would fill the pipe and stall the child.
                        let data = capture ? pipe.fileHandleForReading.readDataToEndOfFile() : Data()
                        process.waitUntilExit()
                        if running.wasCancelled {
                            throw CancellationError()
                        }
                        guard process.terminationStatus == 0 else { throw RecognizerInstallError.extractFailed }
                        continuation.resume(returning: String(bytes: data, encoding: .utf8) ?? "")
                    } catch {
                        continuation.resume(throwing: error)
                    }
                }
            }
        } onCancel: {
            running.cancel()
        }
    }
}

/// A `Process` that can be cancelled from another thread, before or after it starts.
private final class RunningProcess: @unchecked Sendable {
    private let lock = NSLock()
    private let process: Process
    private var cancelled = false

    init(_ process: Process) {
        self.process = process
    }

    var wasCancelled: Bool {
        lock.lock()
        defer { lock.unlock() }
        return cancelled
    }

    func start() throws {
        lock.lock()
        defer { lock.unlock() }
        if cancelled {
            throw CancellationError()
        }
        try process.run()
    }

    func cancel() {
        lock.lock()
        defer { lock.unlock() }
        cancelled = true
        if process.isRunning {
            process.terminate()
        }
    }
}
