// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import SottoDesign
import Supervisor
import SwiftUI

/// The one-line answer to "is this Mac well?", above the health dashboard.
///
/// A pure value rather than a view body, so the wording is decided and tested in one
/// place. It leads with the count that matters (how much of the fleet is actually up)
/// and appends only what was really measured: nothing running means no CPU or memory
/// clause at all, rather than a confident pair of zeros.
public struct FleetSummary: Equatable {
    /// The editorial headline, the same wording the menu-bar panel uses.
    public let title: String
    /// The accent color for the headline.
    public let accent: Color
    /// The supporting line: running count, then whatever was measured.
    public let detail: String

    /// Builds the summary for a fleet.
    ///
    /// - Parameters:
    ///   - health: The aggregate fleet health.
    ///   - services: Every managed service with its current state and telemetry.
    public init(health: SupervisorHealth, services: [PanelService]) {
        let presentation = HealthPresentation(for: health)
        title = presentation.title
        accent = presentation.accent

        let running = services.filter { $0.state == .running }.count
        let fleet = FleetTelemetry(summarizing: services.compactMap(\.telemetry))
        var parts = ["\(running) of \(services.count) running"]
        if let cpuPercent = fleet.cpuPercent {
            parts.append("\(TelemetryFormat.cpu(cpuPercent)) CPU")
        }
        if let residentBytes = fleet.residentBytes {
            parts.append(TelemetryFormat.memory(residentBytes))
        }
        if fleet.restarts > 0 {
            parts.append(TelemetryFormat.restartPhrase(fleet.restarts))
        }
        detail = parts.joined(separator: " · ")
    }
}
