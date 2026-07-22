// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import Foundation

/// An incremental Server-Sent Events decoder (`docs/specs/api.md` section 8.2).
///
/// It is fed one line at a time and returns the payload of every event that line
/// completed. The rules it implements are the SSE ones the orchestrator relies on:
///
/// - A blank line dispatches the accumulated event; a block with no `data` field
///   dispatches nothing.
/// - Several `data:` fields in one block join with newlines.
/// - Exactly one leading space after the colon is stripped, so `data:  x` is ` x`.
/// - A line starting with `:` is a comment (the keep-alive) and is ignored, as is
///   any field other than `data` (`event:`, `id:`, `retry:`).
///
/// The `[DONE]` sentinel is passed through as its literal six characters rather than
/// being interpreted here, so the caller owns what "the turn ended" means.
struct SSEDecoder {
    private var dataLines: [String] = []
    private var sawData = false

    /// Feeds one line and returns any event payloads it completed.
    ///
    /// - Parameter rawLine: One line of the response body, without its terminator.
    /// - Returns: The payloads of the events this line completed, usually empty.
    mutating func consume(_ rawLine: String) -> [String] {
        // Defensive: a transport that splits only on \n leaves the \r of a CRLF
        // stream on the end of the line, and one stray byte would corrupt the JSON.
        let line = rawLine.hasSuffix("\r") ? String(rawLine.dropLast()) : rawLine

        if line.isEmpty {
            return dispatch()
        }
        if line.hasPrefix(":") {
            return [] // a comment or keep-alive.
        }
        guard let colon = line.firstIndex(of: ":") else {
            return [] // a bare field name with no value carries nothing we need.
        }
        let field = String(line[line.startIndex ..< colon])
        guard field == "data" else {
            return []
        }
        var value = String(line[line.index(after: colon)...])
        if value.hasPrefix(" ") {
            value.removeFirst()
        }
        dataLines.append(value)
        sawData = true
        return []
    }

    /// Flushes an event whose terminating blank line never arrived.
    ///
    /// The orchestrator always terminates its events, but a stream cut mid-event
    /// should surface what was decoded rather than silently drop it.
    ///
    /// - Returns: The trailing payload, or empty when nothing was pending.
    mutating func finish() -> [String] {
        dispatch()
    }

    /// Emits the accumulated block, if it had any `data`, and resets.
    private mutating func dispatch() -> [String] {
        defer {
            dataLines.removeAll()
            sawData = false
        }
        guard sawData else {
            return []
        }
        return [dataLines.joined(separator: "\n")]
    }
}
