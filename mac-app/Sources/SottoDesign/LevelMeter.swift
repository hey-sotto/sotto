// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import Supervisor
import SwiftUI

/// A small equalizer meter standing in for one service's liveliness.
///
/// Running services show a calm moving equalizer, starting services pulse in unison,
/// stopped and failed services are a single flat baseline. Motion is derived from the
/// timeline date, so there is no animation state to manage, and Reduce Motion collapses
/// it to a still shape.
public struct LevelMeter: View {
    private let state: ServiceState
    private let barCount: Int
    private let cpuPercent: Double?
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    /// Creates a meter for a service state.
    ///
    /// - Parameters:
    ///   - state: The service's lifecycle state.
    ///   - barCount: How many bars to draw. Defaults to 4.
    ///   - cpuPercent: Recent CPU use as a percentage of one core, which sets how tall
    ///     the bars swing. Nil (the default) keeps the state-derived motion.
    public init(state: ServiceState, barCount: Int = 4, cpuPercent: Double? = nil) {
        self.state = state
        self.barCount = barCount
        self.cpuPercent = cpuPercent
    }

    public var body: some View {
        let appearance = MeterAppearance(for: state, cpuPercent: cpuPercent)
        let animate = appearance.isAnimated && !reduceMotion
        TimelineView(.animation(minimumInterval: 1.0 / 20.0, paused: !animate)) { timeline in
            Canvas { context, size in
                draw(in: context, size: size, appearance: appearance, date: timeline.date)
            }
        }
        .frame(width: 22, height: 16)
        .accessibilityHidden(true)
    }

    private func draw(in context: GraphicsContext, size: CGSize, appearance: MeterAppearance, date: Date) {
        let spacing: CGFloat = 2
        let barWidth = (size.width - spacing * CGFloat(barCount - 1)) / CGFloat(barCount)
        let time = date.timeIntervalSinceReferenceDate
        for index in 0 ..< barCount {
            let height = barHeight(index: index, time: time, maxHeight: size.height, appearance: appearance)
            let originX = CGFloat(index) * (barWidth + spacing)
            let rect = CGRect(x: originX, y: size.height - height, width: barWidth, height: height)
            let path = Path(roundedRect: rect, cornerRadius: 1, style: .continuous)
            context.fill(path, with: .color(appearance.color))
        }
    }

    /// The height of one bar, pure so it can be reasoned about and frozen.
    func barHeight(index: Int, time: TimeInterval, maxHeight: CGFloat, appearance: MeterAppearance) -> CGFloat {
        guard appearance.isAnimated else {
            // Stopped and failed: a single flat baseline.
            return max(2, maxHeight * 0.14)
        }
        let phase: Double = switch state {
        case .starting:
            // All bars rise and fall together: a synchronized "coming up" pulse.
            time * 3.0
        default:
            // Running: each bar offset so the equalizer ripples. The base rate matches the
            // WaveformGlyph so every waveform in the app animates at one consistent speed.
            time * 3.0 + Double(index) * 1.1
        }
        let normalized = (sin(phase) + 1) / 2 // 0...1
        // With a real load reading the swing is scaled by it, so an idle service ripples
        // near the baseline and a saturated one fills the meter exactly (amplitude 1 puts
        // the peak at maxHeight, never past it). With no reading the swing is full, which
        // reads as "alive, amount unknown", and matches how the meter looked before there
        // was any telemetry to read.
        let amplitude = appearance.load.map { 0.1 + 0.9 * $0 } ?? 1
        return max(2, maxHeight * (0.25 + 0.75 * amplitude * normalized))
    }
}

#Preview("Running") {
    LevelMeter(state: .running).padding().background(SottoColor.surface0)
}

#Preview("Starting") {
    LevelMeter(state: .starting).padding().background(SottoColor.surface0)
}

#Preview("Stopped") {
    LevelMeter(state: .stopped).padding().background(SottoColor.surface0)
}
