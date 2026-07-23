// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import Foundation
@testable import Supervisor
import XCTest

/// Tests for the real `proc_pid_rusage` sampler, against this test process itself.
///
/// The rest of the telemetry stack is exercised through a fake sampler, which cannot
/// catch the one thing that can only go wrong here: reading the kernel's counters in the
/// wrong unit. `ri_user_time` and `ri_system_time` are mach absolute time units, and on
/// Apple Silicon one unit is 125/3 nanoseconds, so treating them as nanoseconds reports
/// CPU roughly 42 times too low. That is worse than reporting nothing, and it is
/// invisible without measuring a known burn.
final class LibprocSamplerTests: XCTestCase {
    func testCPUSecondsAreRealSecondsNotRawKernelUnits() {
        let sampler = LibprocSampler()
        guard let before = sampler.sample(pid: getpid()) else {
            return XCTFail("the sampler could not read this test process")
        }

        let burn = 0.2
        let started = Date()
        var sink = 0.0
        while Date().timeIntervalSince(started) < burn {
            sink += (sink + 1).squareRoot()
        }
        let elapsed = Date().timeIntervalSince(started)

        guard let after = sampler.sample(pid: getpid()) else {
            return XCTFail("the sampler could not read this test process")
        }
        let cpuBurned = after.cpuSeconds - before.cpuSeconds
        XCTAssertGreaterThan(sink, 0, "the burn loop must not be optimized away")
        // One thread spinning for `elapsed` seconds burns about `elapsed` CPU-seconds.
        // The bounds are loose (a shared CI runner can preempt this thread), but they are
        // nowhere near loose enough to admit the nanoseconds misreading, which would land
        // two orders of magnitude below the floor.
        XCTAssertGreaterThan(cpuBurned, elapsed * 0.25)
        XCTAssertLessThan(cpuBurned, elapsed * 4)
    }

    func testResidentMemoryIsANonZeroByteCount() {
        guard let sample = LibprocSampler().sample(pid: getpid()) else {
            return XCTFail("the sampler could not read this test process")
        }
        // A running process always holds some physical memory; a zero here would mean the
        // field was read from the wrong offset in the rusage struct.
        XCTAssertGreaterThan(sample.residentBytes, 1_000_000)
    }

    func testAnUnreadableProcessSamplesToNilRatherThanZeros() {
        // A pid that cannot exist stands in for the real case: a child that exited between
        // the liveness check and the sample. Zeros there would render as a confident 0%.
        XCTAssertNil(LibprocSampler().sample(pid: Int32.max))
    }
}
