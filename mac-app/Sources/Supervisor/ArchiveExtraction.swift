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

/// Refuses archive entries that could land outside the staging folder: an absolute path, a `..`
/// component, or a link whose target resolves outside it.
///
/// This is defense in depth. The pinned SHA-256 is the trust anchor: the archive was already
/// proven to be the known upstream file before this runs, and `tar` has its own secure defaults.
enum ArchiveEntryGuard {
    static func validate(_ entries: [ArchiveEntry]) throws {
        for entry in entries {
            guard !entry.path.hasPrefix("/"), !components(entry.path).contains("..") else {
                throw RecognizerInstallError.extractFailed
            }
            switch entry.link {
            case nil:
                break
            case let .symbolic(target):
                let parent = components(entry.path).dropLast()
                try requireInside(target, relativeTo: Array(parent))
            case let .hard(target):
                try requireInside(target, relativeTo: [])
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
        path.split(separator: "/", omittingEmptySubsequences: true).map(String.init)
    }

    /// Walks `target` from `base` and fails if it ever steps above the archive root.
    private static func requireInside(_ target: String, relativeTo base: [String]) throws {
        guard !target.hasPrefix("/") else { throw RecognizerInstallError.extractFailed }
        var depth = base.count
        for part in components(target) {
            if part == ".." {
                depth -= 1
            } else if part != "." {
                depth += 1
            }
            if depth < 0 {
                throw RecognizerInstallError.extractFailed
            }
        }
    }
}

/// Unpacks with the system `tar`, which reads bzip2. It lists the entries first and refuses a
/// hostile one (see `ArchiveEntryGuard`) before anything is written.
public struct TarArchiveExtractor: ArchiveExtracting {
    /// Creates the extractor.
    public init() {}

    public func extract(archive: URL, into directory: URL) throws {
        let listing = try run(["-tvjf", archive.path], capture: true)
        try ArchiveEntryGuard.validate(ArchiveEntryGuard.parse(verboseListing: listing))
        _ = try run(["-xjf", archive.path, "-C", directory.path], capture: false)
    }

    private func run(_ arguments: [String], capture: Bool) throws -> String {
        let process = Process()
        process.executableURL = URL(fileURLWithPath: "/usr/bin/tar")
        process.arguments = arguments
        let pipe = Pipe()
        process.standardOutput = capture ? pipe : FileHandle.nullDevice
        process.standardError = FileHandle.nullDevice
        try process.run()
        // Read before waiting: a large listing would fill the pipe and stall the child.
        let data = capture ? pipe.fileHandleForReading.readDataToEndOfFile() : Data()
        process.waitUntilExit()
        guard process.terminationStatus == 0 else { throw RecognizerInstallError.extractFailed }
        return String(bytes: data, encoding: .utf8) ?? ""
    }
}
