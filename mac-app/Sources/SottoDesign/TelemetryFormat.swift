// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import Foundation

/// How raw process telemetry reads on screen.
///
/// Kept beside the other presentation mappings so the wording is decided (and tested)
/// once rather than re-spelled inside every view. The rule that matters most: an
/// unmeasured value renders as a dash, never as a zero. A stopped service showing "0%"
/// and an idle one showing "0%" would be the same pixels for two different facts.
///
/// Formatting is deliberately hand-rolled with `String(format:)` rather than the
/// locale-aware formatters: these are diagnostic numbers in a fixed-width column, and
/// they should read identically whatever the machine's region is set to.
public enum TelemetryFormat {
    /// The placeholder for a value that was not measured.
    public static let unknown = "--"

    /// Formats CPU use as a percentage of one core.
    ///
    /// A decimal is kept while the number is small (the difference between 0.4% and 7%
    /// is real) and dropped once it is large, where the digit is noise. Multi-core use
    /// is reported past 100, the way `top` does.
    ///
    /// - Parameter percent: Percent of one core, or nil if unmeasured.
    /// - Returns: For example `7.5%`, `15%`, or `--`.
    public static func cpu(_ percent: Double?) -> String {
        guard let percent else {
            return unknown
        }
        // `.rounded()` before the whole-number format, here and in `memory`: printf rounds
        // halves to even, so 74.5 would come out 74, which reads as an off-by-one bug in a
        // diagnostic number rather than as the rounding rule it is.
        return percent < 10
            ? String(format: "%.1f%%", percent)
            : String(format: "%.0f%%", percent.rounded())
    }

    /// Formats resident memory in the unit an operator thinks in.
    ///
    /// Decimal units (1000-based), matching Activity Monitor and the Finder, so a
    /// number here can be compared with one there without a conversion in the head.
    ///
    /// - Parameter bytes: Resident set size in bytes, or nil if unmeasured.
    /// - Returns: For example `512 KB`, `75 MB`, `18.3 GB`, or `--`.
    public static func memory(_ bytes: UInt64?) -> String {
        guard let bytes else {
            return unknown
        }
        let value = Double(bytes)
        if value >= 1_000_000_000 {
            return String(format: "%.1f GB", value / 1_000_000_000)
        }
        if value >= 1_000_000 {
            return String(format: "%.0f MB", (value / 1_000_000).rounded())
        }
        return String(format: "%.0f KB", (value / 1000).rounded())
    }

    /// Formats how long a service has been up, coarsening as it grows.
    ///
    /// Seconds matter for something that just came up; days matter for something that
    /// has been up since the mini was last rebooted. Nothing in between needs both.
    ///
    /// - Parameter interval: Seconds of uptime, or nil if the service is not running.
    /// - Returns: For example `42s`, `10m`, `2h 30m`, `4d 3h`, or `--`.
    public static func uptime(_ interval: TimeInterval?) -> String {
        guard let interval, interval >= 0 else {
            return unknown
        }
        let seconds = Int(interval)
        if seconds < 60 {
            return "\(seconds)s"
        }
        if seconds < 3600 {
            return "\(seconds / 60)m"
        }
        if seconds < 86400 {
            return "\(seconds / 3600)h \(seconds % 3600 / 60)m"
        }
        return "\(seconds / 86400)d \(seconds % 86400 / 3600)h"
    }

    /// Formats the automatic restart count.
    ///
    /// "none" rather than "0": a zero in a column of numbers reads as a measurement, and
    /// the whole point of this field is that anything above zero deserves a look.
    ///
    /// - Parameter count: Automatic restarts spent on the service.
    /// - Returns: `none`, or the count.
    public static func restarts(_ count: Int) -> String {
        count == 0 ? "none" : "\(count)"
    }

    /// Pluralizes the restart count for the fleet summary line.
    ///
    /// - Parameter count: Automatic restarts across the fleet.
    /// - Returns: For example `1 restart` or `5 restarts`.
    public static func restartPhrase(_ count: Int) -> String {
        count == 1 ? "1 restart" : "\(count) restarts"
    }
}
