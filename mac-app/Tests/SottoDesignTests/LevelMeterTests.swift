// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import CoreGraphics
import Foundation
@testable import SottoDesign
import Supervisor
import Testing

/// Tests for the meter's bar geometry, which is pure and therefore assertable without
/// rendering anything.
@Suite("Level meter geometry")
struct LevelMeterTests {
    private let maxHeight: CGFloat = 100

    /// The tallest bar the meter draws for a given appearance, sampled across a full
    /// cycle of the animation so the peak is found rather than assumed.
    private func peak(_ meter: LevelMeter, appearance: MeterAppearance) -> CGFloat {
        stride(from: 0.0, through: 4.0, by: 0.01)
            .map { meter.barHeight(index: 0, time: $0, maxHeight: maxHeight, appearance: appearance) }
            .max() ?? 0
    }

    @Test("a saturated service fills the meter without overflowing it")
    func saturatedPeak() {
        // The bars are drawn into a fixed canvas, so a peak above maxHeight is clipped:
        // 75%, 100%, and 300% of a core would all look identical, which defeats the point
        // of driving the meter from real load.
        let meter = LevelMeter(state: .running, cpuPercent: 100)
        let height = peak(meter, appearance: MeterAppearance(for: .running, cpuPercent: 100))
        #expect(height <= maxHeight)
        #expect(height > maxHeight * 0.95)
    }

    @Test("an idle service ripples near the baseline")
    func idlePeak() {
        let meter = LevelMeter(state: .running, cpuPercent: 0)
        let height = peak(meter, appearance: MeterAppearance(for: .running, cpuPercent: 0))
        #expect(height < maxHeight * 0.4)
    }

    @Test("a busy service is visibly taller than an idle one")
    func loadIsOrdered() {
        let idle = peak(
            LevelMeter(state: .running, cpuPercent: 5),
            appearance: MeterAppearance(for: .running, cpuPercent: 5)
        )
        let busy = peak(
            LevelMeter(state: .running, cpuPercent: 80),
            appearance: MeterAppearance(for: .running, cpuPercent: 80)
        )
        #expect(busy > idle * 1.5)
    }

    @Test("with no reading the meter keeps its full pre-telemetry swing")
    func unknownLoadKeepsTheOldSwing() {
        let meter = LevelMeter(state: .running)
        let height = peak(meter, appearance: MeterAppearance(for: .running))
        #expect(height <= maxHeight)
        #expect(height > maxHeight * 0.95)
    }

    @Test("a still meter is a flat baseline whatever the last reading said")
    func stillStatesIgnoreLoad() {
        let meter = LevelMeter(state: .failed, cpuPercent: 90)
        let height = peak(meter, appearance: MeterAppearance(for: .failed, cpuPercent: 90))
        #expect(height < maxHeight * 0.2)
    }
}
