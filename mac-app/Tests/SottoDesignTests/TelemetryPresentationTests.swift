// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

@testable import SottoDesign
import Supervisor
import Testing

/// Tests for how raw process telemetry reads on screen.
///
/// The formatting lives beside the other presentation mappings so it is asserted once
/// here rather than re-spelled inside every view, and so the "unknown" case (a stopped
/// service, or a sample the kernel would not answer) is never rendered as a zero.
@Suite("Telemetry presentation")
struct TelemetryPresentationTests {
    @Test("an unknown reading is a dash, never a zero")
    func unknownReadings() {
        #expect(TelemetryFormat.cpu(nil) == "--")
        #expect(TelemetryFormat.memory(nil) == "--")
        #expect(TelemetryFormat.uptime(nil) == "--")
    }

    @Test("CPU keeps a decimal while it is small and drops it once it is large")
    func cpuFormatting() {
        #expect(TelemetryFormat.cpu(0) == "0.0%")
        #expect(TelemetryFormat.cpu(7.46) == "7.5%")
        #expect(TelemetryFormat.cpu(15.2) == "15%")
        // Multi-core, the way `top` reports it: not clamped to 100.
        #expect(TelemetryFormat.cpu(312.7) == "313%")
    }

    @Test("memory reads in the unit an operator thinks in")
    func memoryFormatting() {
        #expect(TelemetryFormat.memory(512_000) == "512 KB")
        #expect(TelemetryFormat.memory(74_500_000) == "75 MB")
        #expect(TelemetryFormat.memory(18_300_000_000) == "18.3 GB")
    }

    @Test("uptime coarsens as it grows")
    func uptimeFormatting() {
        #expect(TelemetryFormat.uptime(42) == "42s")
        #expect(TelemetryFormat.uptime(605) == "10m")
        #expect(TelemetryFormat.uptime(9000) == "2h 30m")
        #expect(TelemetryFormat.uptime(356_400) == "4d 3h")
    }

    @Test("a service that has never been restarted says so in words")
    func restartFormatting() {
        // "none" rather than "0": a zero in a column of numbers reads as a measurement,
        // and the point of this field is that anything above zero is worth a look.
        #expect(TelemetryFormat.restarts(0) == "none")
        #expect(TelemetryFormat.restarts(1) == "1")
        #expect(TelemetryFormat.restarts(3) == "3")
    }

    @Test("meter motion follows real CPU when it is known")
    func meterLoad() {
        // The meters used to animate from lifecycle state alone, so a wedged service and
        // a busy one looked identical. A known CPU reading now sets the amplitude.
        #expect(MeterAppearance(for: .running, cpuPercent: 50).load == 0.5)
        #expect(MeterAppearance(for: .running, cpuPercent: 0).load == 0)
        #expect(MeterAppearance(for: .running).load == nil)
    }

    @Test("a saturated service pins the meter rather than overflowing it")
    func meterLoadClamps() {
        #expect(MeterAppearance(for: .running, cpuPercent: 640).load == 1)
        #expect(MeterAppearance(for: .running, cpuPercent: -1).load == 0)
    }

    @Test("CPU never revives a meter the state says is still")
    func meterLoadDoesNotOverrideState() {
        // A stale reading from a service that has since failed must not animate it.
        let failed = MeterAppearance(for: .failed, cpuPercent: 90)
        #expect(failed.isAnimated == false)
        #expect(failed.color == SottoColor.peach)
    }
}
