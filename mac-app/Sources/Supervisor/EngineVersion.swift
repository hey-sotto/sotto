// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import Foundation

/// A model engine (Ollama) release version, read from either `GET /api/version` or the
/// binary's own `--version` output.
///
/// Parsing is tolerant because the two sources differ: the API returns a bare number,
/// the binary prints a sentence ("ollama version is 0.x.y"), and a client run against no
/// server adds warning lines. Equality compares the normalized text, so a pre-release
/// (`1.2.3-rc1`) is a different engine from its release.
public struct EngineVersion: Sendable, Equatable, Hashable {
    /// The normalized version, without a leading `v`.
    public let text: String

    /// Creates a version from text already known to be a version.
    ///
    /// - Parameter text: A normalized version such as `1.2.3`.
    public init(text: String) {
        self.text = text
    }

    /// Parses a version out of free text.
    ///
    /// - Parameter raw: A bare version, `v`-prefixed version, or a line of tool output.
    /// - Returns: The first `major.minor.patch[-suffix]` found, or nil when none is.
    public init?(parsing raw: String) {
        guard let match = raw.firstMatch(of: Self.pattern) else {
            return nil
        }
        text = String(match.output)
    }

    private static let pattern = #/\d+\.\d+\.\d+(?:-[0-9A-Za-z.]+)?/#
}
