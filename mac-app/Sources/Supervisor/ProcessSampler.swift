// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

import Darwin
import Foundation

/// One instantaneous reading of a child process's resource use.
///
/// CPU is reported as cumulative seconds burned, not as a rate: a rate only exists
/// between two readings, and deciding it here would hide the sampling interval from the
/// caller that actually knows it.
public struct ProcessSample: Sendable, Equatable {
    /// Total user plus system CPU time the process has consumed, in seconds.
    public let cpuSeconds: TimeInterval
    /// Resident set size in bytes: the physical memory the process holds right now.
    public let residentBytes: UInt64

    /// Creates a sample.
    ///
    /// - Parameters:
    ///   - cpuSeconds: Cumulative user plus system CPU seconds.
    ///   - residentBytes: Resident set size in bytes.
    public init(cpuSeconds: TimeInterval, residentBytes: UInt64) {
        self.cpuSeconds = cpuSeconds
        self.residentBytes = residentBytes
    }
}

/// Reads the resource use of a process by pid.
///
/// Injecting this keeps the supervisor's telemetry arithmetic testable without spawning
/// a real child or waiting for real CPU time to accumulate.
public protocol ProcessSampler: Sendable {
    /// Samples the process with the given pid.
    ///
    /// - Parameter pid: The process to read.
    /// - Returns: The reading, or nil when the process cannot be read (it exited, or it
    ///   is not ours to inspect).
    func sample(pid: Int32) -> ProcessSample?

    /// When the process started, or nil when unknown. Gives an adopted process its real uptime.
    func startDate(pid: Int32) -> Date?
}

public extension ProcessSampler {
    func startDate(pid _: Int32) -> Date? {
        nil
    }
}

/// The production sampler, over `proc_pid_rusage`.
///
/// It reads the kernel's own accounting for a process the supervisor owns, which needs
/// no entitlement and no subprocess: shelling out to `ps` on every monitor tick, for
/// every service, would cost more than the numbers are worth. A failed read is reported
/// as nil rather than as zeros, so a service whose process vanished between the liveness
/// check and the sample shows "unknown" instead of a confidently wrong 0%.
public struct LibprocSampler: ProcessSampler {
    /// Creates a sampler.
    public init() {}

    public func sample(pid: Int32) -> ProcessSample? {
        var info = rusage_info_current()
        let result = withUnsafeMutablePointer(to: &info) { pointer -> Int32 in
            pointer.withMemoryRebound(to: rusage_info_t?.self, capacity: 1) { rebound in
                proc_pid_rusage(pid, RUSAGE_INFO_CURRENT, rebound)
            }
        }
        guard result == 0 else {
            return nil
        }
        // ri_user_time and ri_system_time are cumulative mach absolute time units, NOT
        // nanoseconds. On Apple Silicon one unit is 125/3 ns, so reading them as
        // nanoseconds would report CPU about 42 times too low: a saturated model engine
        // would render as a few percent. The conversion is a no-op on Intel, where the
        // timebase is 1/1.
        let ticks = Double(info.ri_user_time) + Double(info.ri_system_time)
        return ProcessSample(
            cpuSeconds: ticks * Self.nanosecondsPerTick / 1_000_000_000,
            residentBytes: info.ri_resident_size
        )
    }

    public func startDate(pid: Int32) -> Date? {
        guard let info = AutobumpLock.kernelBSDInfo(pid) else {
            return nil
        }
        let seconds = TimeInterval(info.pbi_start_tvsec) + TimeInterval(info.pbi_start_tvusec) / 1_000_000
        return Date(timeIntervalSince1970: seconds)
    }

    /// Nanoseconds per mach absolute time unit, read once (the timebase is fixed for the
    /// life of the machine).
    private static let nanosecondsPerTick: Double = {
        var timebase = mach_timebase_info_data_t()
        guard mach_timebase_info(&timebase) == KERN_SUCCESS, timebase.denom != 0 else {
            return 1
        }
        return Double(timebase.numer) / Double(timebase.denom)
    }()
}
