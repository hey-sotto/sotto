// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import SottoDesign
import Supervisor
import SwiftUI

/// One service's live numbers: CPU, memory, uptime, restarts.
///
/// Four labeled readings on one line, in the order an operator reads them: what it is
/// costing right now, then how long it has held together. Unmeasured values render as a
/// dash rather than a zero (see `TelemetryFormat`).
public struct ServiceTelemetryStrip: View {
    private let telemetry: ServiceTelemetry?

    /// Creates the strip.
    ///
    /// - Parameter telemetry: The service's readings, or nil when there are none yet.
    public init(telemetry: ServiceTelemetry?) {
        self.telemetry = telemetry
    }

    public var body: some View {
        HStack(alignment: .top, spacing: 28) {
            reading("CPU", TelemetryFormat.cpu(telemetry?.cpuPercent))
            reading("Memory", TelemetryFormat.memory(telemetry?.residentBytes))
            reading("Uptime", TelemetryFormat.uptime(telemetry?.uptime))
            reading("Restarts", TelemetryFormat.restarts(telemetry?.restarts ?? 0), isNotable: hasRestarted)
        }
        .accessibilityElement(children: .combine)
    }

    /// Whether the restart count is worth calling out in the trouble color.
    private var hasRestarted: Bool {
        (telemetry?.restarts ?? 0) > 0
    }

    private func reading(_ label: String, _ value: String, isNotable: Bool = false) -> some View {
        VStack(alignment: .leading, spacing: 2) {
            Text(label.uppercased())
                .font(SottoFont.body(size: 10, weight: .semibold))
                .tracking(0.8)
                .foregroundStyle(SottoColor.slate)
            Text(value)
                .font(SottoFont.body(size: 15, weight: .medium))
                .monospacedDigit()
                .foregroundStyle(isNotable ? SottoColor.peach : SottoColor.mint)
        }
        .accessibilityLabel("\(label) \(value)")
    }
}

#Preview {
    ServiceTelemetryStrip(
        telemetry: ServiceTelemetry(
            cpuPercent: 143.2, residentBytes: 18_300_000_000, uptime: 9000, restarts: 1
        )
    )
    .padding()
    .background(SottoColor.surface0)
}
