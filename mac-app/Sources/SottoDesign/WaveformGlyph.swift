// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import Supervisor
import SwiftUI

/// The living master waveform: the SOTTO signature, shown tiny in the menu-bar icon and
/// large in the panel header.
///
/// Its color and motion express the aggregate `SupervisorHealth`: a calm teal ripple
/// when healthy, still amber when degraded, a flat peach break when failed, and a quiet
/// baseline when idle. The `tint` override lets the menu-bar rendering draw it as a
/// monochrome template that adopts the menu bar's own color.
public struct WaveformGlyph: View {
    private let health: SupervisorHealth
    private let barCount: Int
    private let tint: Color?
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    /// Creates the glyph.
    ///
    /// - Parameters:
    ///   - health: The aggregate fleet health that drives color and motion.
    ///   - barCount: How many bars to draw. Defaults to 9.
    ///   - tint: Overrides the health accent (used for the template menu-bar icon).
    public init(health: SupervisorHealth, barCount: Int = 9, tint: Color? = nil) {
        self.health = health
        self.barCount = barCount
        self.tint = tint
    }

    public var body: some View {
        let presentation = HealthPresentation(for: health)
        let animate = presentation.isAnimated && !reduceMotion
        let color = tint ?? presentation.accent
        TimelineView(.animation(minimumInterval: 1.0 / 20.0, paused: !animate)) { timeline in
            Canvas { context, size in
                draw(in: context, size: size, color: color, date: timeline.date)
            }
        }
        // A Canvas inside a TimelineView produces no accessibility element of its own, so the
        // element has to be created before it can be labelled. This one is the menu-bar icon:
        // the only thing on screen when the window is closed. Call sites that already state the
        // health in words beside it (the panel header, the sidebar footer) hide it instead.
        .accessibilityElement()
        .accessibilityLabel("Sotto, \(presentation.title)")
    }

    private func draw(in context: GraphicsContext, size: CGSize, color: Color, date: Date) {
        let spacing = size.width * 0.03
        let barWidth = (size.width - spacing * CGFloat(barCount - 1)) / CGFloat(barCount)
        let time = date.timeIntervalSinceReferenceDate
        for index in 0 ..< barCount {
            let fraction = barFraction(index: index, time: time)
            let height = max(size.height * 0.12, size.height * fraction)
            let originX = CGFloat(index) * (barWidth + spacing)
            let originY = (size.height - height) / 2 // centered vertically
            let rect = CGRect(x: originX, y: originY, width: barWidth, height: height)
            let path = Path(roundedRect: rect, cornerRadius: barWidth / 2, style: .continuous)
            context.fill(path, with: .color(color))
        }
    }

    /// The 0...1 height fraction of a bar. Pure, so previews and Reduce Motion are stable.
    func barFraction(index: Int, time: TimeInterval) -> CGFloat {
        switch health {
        case .failed:
            // A broken, mostly flat line: a couple of bars spike to read as an alert.
            return (index == barCount / 2) ? 0.9 : 0.16
        case .idle:
            return 0.16
        case .degraded:
            // Working: the same base rate as everything else, a calmer amplitude.
            let phase = time * 3.0 + Double(index) * 0.9
            return 0.25 + 0.5 * (sin(phase) + 1) / 2
        case .healthy:
            let phase = time * 3.0 + Double(index) * 0.7
            return 0.25 + 0.7 * (sin(phase) + 1) / 2
        }
    }
}

#Preview("Healthy") {
    WaveformGlyph(health: .healthy).frame(width: 220, height: 44).padding().background(SottoColor.surface0)
}

#Preview("Degraded") {
    WaveformGlyph(health: .degraded).frame(width: 220, height: 44).padding().background(SottoColor.surface0)
}

#Preview("Failed") {
    WaveformGlyph(health: .failed).frame(width: 220, height: 44).padding().background(SottoColor.surface0)
}

#Preview("Menu bar icon") {
    WaveformGlyph(health: .healthy, barCount: 5, tint: .primary).frame(width: 18, height: 16)
}
