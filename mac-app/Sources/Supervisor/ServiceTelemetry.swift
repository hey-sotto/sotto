// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import Foundation

/// What one supervised service is costing right now, plus how much trouble it has had.
///
/// Every live reading is optional and nil means "not measured", never zero: a stopped
/// service and an idle one are different facts, and a dashboard that renders both as 0%
/// is lying about one of them. `restarts` is the exception, an always-known count,
/// because it is the supervisor's own bookkeeping rather than a reading of a process.
public struct ServiceTelemetry: Sendable, Equatable {
    /// Recent CPU use as a percentage of one core, so a service on three cores reads
    /// ~300%, the way `top` reports it. Nil until two samples exist.
    public let cpuPercent: Double?
    /// Resident set size in bytes, or nil when nothing has been sampled.
    public let residentBytes: UInt64?
    /// How long the current process has been up, or nil when the service is not running.
    public let uptime: TimeInterval?
    /// Automatic restarts since the last operator action.
    ///
    /// Distinct from the supervisor's restart *budget*, which counts consecutive failures
    /// and resets on every healthy tick. This one survives a recovery, because a service
    /// that crashes and comes back every ten minutes is the one worth showing a human.
    public let restarts: Int

    /// Creates a telemetry value.
    ///
    /// - Parameters:
    ///   - cpuPercent: Recent CPU use as a percentage of one core, or nil if unmeasured.
    ///   - residentBytes: Resident set size in bytes, or nil if unmeasured.
    ///   - uptime: Seconds the current process has been up, or nil if not running.
    ///   - restarts: Automatic restarts spent on this service.
    public init(
        cpuPercent: Double? = nil,
        residentBytes: UInt64? = nil,
        uptime: TimeInterval? = nil,
        restarts: Int = 0
    ) {
        self.cpuPercent = cpuPercent
        self.residentBytes = residentBytes
        self.uptime = uptime
        self.restarts = restarts
    }
}

/// The whole fleet's cost in one value, for the dashboard header.
///
/// The per-service numbers say where the machine's time and memory went; this says how
/// much of the machine Sotto is using at all, which is the question an operator asks
/// first on a box they also use for other things.
public struct FleetTelemetry: Sendable, Equatable {
    /// Summed CPU percentage across the services that reported one, or nil if none did.
    public let cpuPercent: Double?
    /// Summed resident bytes across the services that reported one, or nil if none did.
    public let residentBytes: UInt64?
    /// Total automatic restarts across the fleet.
    public let restarts: Int

    /// Sums what the fleet actually measured.
    ///
    /// Unmeasured values are skipped rather than counted as zero, and a total stays nil
    /// until at least one service contributes to it, so "nothing is running" never reads
    /// as "everything is free".
    ///
    /// - Parameter telemetry: Every managed service's current telemetry.
    public init(summarizing telemetry: some Collection<ServiceTelemetry>) {
        let cpus = telemetry.compactMap(\.cpuPercent)
        let memories = telemetry.compactMap(\.residentBytes)
        cpuPercent = cpus.isEmpty ? nil : cpus.reduce(0, +)
        residentBytes = memories.isEmpty ? nil : memories.reduce(0, +)
        restarts = telemetry.reduce(0) { $0 + $1.restarts }
    }
}
