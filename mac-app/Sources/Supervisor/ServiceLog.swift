// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import Foundation

/// Which of a child process's two output streams a captured line came from.
///
/// Kept separate rather than merged into one stream because it is the only signal the
/// viewer has for "this looks like trouble": most of these services write ordinary
/// progress to stdout and complaints to stderr.
public enum ServiceLogStream: String, Sendable, CaseIterable {
    /// The child's standard output.
    case stdout
    /// The child's standard error.
    case stderr
}

/// One captured line of a supervised service's output.
///
/// The identity is a store-assigned sequence number, not a UUID: it makes the ordering
/// explicit for the viewer's scroll-to-newest and keeps tests deterministic.
public struct ServiceLogLine: Sendable, Equatable, Identifiable {
    /// A monotonically increasing sequence number, assigned by the store on append.
    public let id: Int
    /// The service that emitted the line.
    public let service: ManagedService
    /// The stream it arrived on.
    public let stream: ServiceLogStream
    /// When the store received it.
    public let timestamp: Date
    /// The line's text, with no trailing newline.
    public let text: String

    /// Creates a captured line.
    ///
    /// - Parameters:
    ///   - id: The store-assigned sequence number.
    ///   - service: The emitting service.
    ///   - stream: The stream it arrived on.
    ///   - timestamp: When it was received.
    ///   - text: The line's text, without a trailing newline.
    public init(
        id: Int,
        service: ManagedService,
        stream: ServiceLogStream,
        timestamp: Date,
        text: String
    ) {
        self.id = id
        self.service = service
        self.stream = stream
        self.timestamp = timestamp
        self.text = text
    }
}

/// Where captured output goes.
///
/// The runner depends on this rather than on the store so a test can launch a real child
/// process and assert on what came out of its pipes without any persistence in the way.
/// `append` is synchronous and non-throwing on purpose: it is called from Dispatch's pipe
/// read handlers, where an `await` would reorder a stream's own lines and a thrown error
/// would have nowhere to go.
public protocol ServiceLogSink: Sendable {
    /// Records one captured line.
    ///
    /// - Parameters:
    ///   - service: The service that emitted it.
    ///   - stream: The stream it arrived on.
    ///   - text: The line's text, without a trailing newline.
    func append(service: ManagedService, stream: ServiceLogStream, text: String)
}

/// The read side of the log store, as the UI sees it.
public protocol ServiceLogReading: Sendable {
    /// The retained lines for a service, oldest first.
    ///
    /// - Parameter service: The service to read.
    func lines(for service: ManagedService) -> [ServiceLogLine]

    /// Empties a service's retained buffer. The persisted file is left alone.
    ///
    /// - Parameter service: The service to clear.
    func clear(_ service: ManagedService)

    /// The retained lines rendered as a plain-text log, ready to save or paste.
    ///
    /// - Parameter service: The service to export.
    func exportText(for service: ManagedService) -> String
}

/// Where the persisted copy of a captured line is written.
///
/// Injecting this keeps the store's buffering logic testable without touching the disk,
/// and keeps the rotation policy in one place.
public protocol ServiceLogWriter: Sendable {
    /// Appends one already-formatted line to a service's log file.
    ///
    /// - Parameters:
    ///   - line: The formatted line, without a trailing newline.
    ///   - service: The service the line belongs to.
    func write(_ line: String, for service: ManagedService)
}

/// Reassembles whole lines out of the arbitrary byte chunks a pipe hands over.
///
/// A `readabilityHandler` gets whatever happened to be buffered, which splits lines at
/// unpredictable points and would otherwise fill the viewer with fragments. The tail of a
/// chunk that has no newline yet is held until the rest of the line arrives; `flush`
/// releases it when the stream reaches EOF, so a last line printed without a newline (a
/// crash message, very often) is not silently dropped.
///
/// Splitting happens on the bytes, not on a decoded `String`, for two reasons. A chunk
/// can end mid-way through a multi-byte character, which would decode to nothing and lose
/// the whole chunk. And Swift treats `\r\n` as one `Character`, so a `String`-level search
/// for `\n` silently never matches CRLF output. Byte `0x0A` never occurs inside a UTF-8
/// multi-byte sequence, so scanning for it is exact.
struct LogLineAssembler {
    private static let newline: UInt8 = 0x0A
    private static let carriageReturn: UInt8 = 0x0D

    private let maximumPendingBytes: Int
    private var pending = Data()

    /// Creates an assembler.
    ///
    /// - Parameter maximumPendingBytes: How much of an unterminated line to hold before
    ///   releasing it as a line of its own. Defaults to 64 KiB. Not every service ends
    ///   its output with newlines: one drawing a progress bar with carriage returns emits
    ///   no newline for its whole run, and holding that would grow without bound and show
    ///   the operator nothing until the process exited.
    init(maximumPendingBytes: Int = 64 << 10) {
        self.maximumPendingBytes = max(1, maximumPendingBytes)
    }

    /// Consumes a chunk and returns whatever complete lines it finished.
    ///
    /// - Parameter chunk: Raw bytes read from the pipe.
    /// - Returns: The complete lines, in order, without their newlines.
    mutating func consume(_ chunk: Data) -> [String] {
        guard !chunk.isEmpty else {
            return []
        }
        pending.append(chunk)
        var lines: [String] = []
        while let newline = pending.firstIndex(of: Self.newline) {
            lines.append(Self.decode(pending[pending.startIndex ..< newline]))
            pending = Data(pending[pending.index(after: newline)...])
        }
        if pending.count >= maximumPendingBytes {
            lines.append(Self.decode(pending[...]))
            pending = Data()
        }
        return lines
    }

    /// Releases the held partial line, if any, and forgets it.
    ///
    /// - Returns: The trailing partial line as a single-element array, or none.
    mutating func flush() -> [String] {
        guard !pending.isEmpty else {
            return []
        }
        let tail = Self.decode(pending[...])
        pending = Data()
        return [tail]
    }

    /// Decodes one line's bytes, dropping a CRLF carriage return.
    ///
    /// Lossy decoding on purpose: a service that emits a stray non-UTF-8 byte should show
    /// a replacement character in the viewer, not lose the line.
    private static func decode(_ bytes: Data) -> String {
        var line = bytes
        if line.last == carriageReturn {
            line = line.dropLast()
        }
        // Lossy on purpose, so the failable initializer the lint rule prefers is wrong
        // here: a service that emits one stray byte should cost that byte, not the line.
        // swiftlint:disable:next optional_data_string_conversion
        return String(decoding: line, as: UTF8.self)
    }
}
