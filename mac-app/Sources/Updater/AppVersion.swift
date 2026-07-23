// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import Foundation

/// A release version, ordered the way a human expects.
///
/// Sotto versions come from the top-level `VERSION` file (`0.14.2`), macOS reports its
/// own as two or three numbers, and engine builds can carry a `-dev` suffix, so this
/// parses all three shapes into one comparable value. Comparison is numeric per
/// component (`0.9` is older than `0.10`, which a string compare gets backwards) and a
/// prerelease sorts before the release it leads to, so a `-dev` build never looks newer
/// than the release that supersedes it.
public struct AppVersion: Sendable, Hashable, Comparable, CustomStringConvertible, LosslessStringConvertible {
    /// The dotted numeric components, in order, with no trailing padding.
    public let numbers: [Int]
    /// The prerelease identifier after the first `-`, or nil for a plain release.
    public let prerelease: String?

    /// Parses a version, returning nil for anything that is not one.
    ///
    /// Accepts an optional `v` prefix and surrounding whitespace. Every dotted component
    /// must be a non-negative integer; a missing component reads as zero, so `14` and
    /// `14.0.0` are the same version.
    ///
    /// Arguments:
    ///     text: The version text, for example `0.14.2` or `1.0.0-rc.1`.
    public init?(_ text: String) {
        var body = text.trimmingCharacters(in: .whitespacesAndNewlines)
        if body.hasPrefix("v") || body.hasPrefix("V") {
            body.removeFirst()
        }
        var suffix: String?
        if let dash = body.firstIndex(of: "-") {
            suffix = String(body[body.index(after: dash)...])
            body = String(body[..<dash])
            if suffix?.isEmpty ?? true {
                return nil
            }
        }
        let parts = body.split(separator: ".", omittingEmptySubsequences: false)
        guard !parts.isEmpty else {
            return nil
        }
        var numbers: [Int] = []
        for part in parts {
            guard !part.isEmpty, part.allSatisfy(\.isNumber), let value = Int(part) else {
                return nil
            }
            numbers.append(value)
        }
        self.numbers = numbers
        prerelease = suffix
    }

    /// The components with meaningless trailing zeros dropped, so `1.0` and `1.0.0` are
    /// one value for equality and hashing while `description` still prints what it read.
    private var significantNumbers: [Int] {
        var trimmed = numbers
        while trimmed.count > 1, trimmed.last == 0 {
            trimmed.removeLast()
        }
        return trimmed
    }

    public static func == (lhs: AppVersion, rhs: AppVersion) -> Bool {
        lhs.significantNumbers == rhs.significantNumbers && lhs.prerelease == rhs.prerelease
    }

    public func hash(into hasher: inout Hasher) {
        hasher.combine(significantNumbers)
        hasher.combine(prerelease)
    }

    /// The version as text, round-tripping what was parsed apart from padding.
    public var description: String {
        let base = numbers.map(String.init).joined(separator: ".")
        guard let prerelease else {
            return base
        }
        return "\(base)-\(prerelease)"
    }

    public static func < (lhs: AppVersion, rhs: AppVersion) -> Bool {
        let width = max(lhs.numbers.count, rhs.numbers.count)
        for index in 0 ..< width {
            let left = index < lhs.numbers.count ? lhs.numbers[index] : 0
            let right = index < rhs.numbers.count ? rhs.numbers[index] : 0
            if left != right {
                return left < right
            }
        }
        switch (lhs.prerelease, rhs.prerelease) {
        case (nil, nil):
            return false
        case (nil, .some):
            // 1.2.0 is newer than 1.2.0-rc.1.
            return false
        case (.some, nil):
            return true
        case let (.some(left), .some(right)):
            return Self.prereleaseIsOlder(left, right)
        }
    }

    /// Orders two prerelease identifiers the way semver does: dot-separated parts,
    /// numeric parts compared as numbers so `rc.9` precedes `rc.10`, and a shorter run
    /// of otherwise equal parts first.
    private static func prereleaseIsOlder(_ lhs: String, _ rhs: String) -> Bool {
        let left = lhs.split(separator: ".")
        let right = rhs.split(separator: ".")
        for index in 0 ..< min(left.count, right.count) {
            let one = left[index]
            let other = right[index]
            if one == other {
                continue
            }
            if let oneNumber = Int(one), let otherNumber = Int(other) {
                return oneNumber < otherNumber
            }
            return one.lexicographicallyPrecedes(other)
        }
        return left.count < right.count
    }
}
