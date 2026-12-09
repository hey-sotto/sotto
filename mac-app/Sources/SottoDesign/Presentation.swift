// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

import Supervisor
import SwiftUI

/// How the aggregate fleet health reads in the panel header and the menu-bar glyph.
///
/// This is a pure value derived from `SupervisorHealth`, so the color, motion, and copy
/// decisions live in one testable place rather than being re-spelled inside views.
public struct HealthPresentation: Equatable, Sendable {
    /// The accent color for the status line and the waveform.
    public let accent: Color
    /// A short editorial status line (Fraunces in the header).
    public let title: String
    /// Whether the waveform gently animates. Only a fully healthy fleet breathes; any
    /// other state is calmer or still so trouble does not read as liveliness.
    public let isAnimated: Bool

    /// Derives the presentation for a fleet health.
    ///
    /// - Parameter health: The aggregate fleet health.
    public init(for health: SupervisorHealth) {
        switch health {
        case .healthy:
            accent = SottoColor.teal
            title = "All healthy"
            isAnimated = true
        case .degraded:
            accent = SottoColor.amber
            title = "Working"
            // "Working" means the fleet is actively changing (starting or partially up),
            // so the waveform moves to convey that something is happening.
            isAnimated = true
        case .failed:
            accent = SottoColor.peach
            title = "Trouble"
            isAnimated = false
        case .idle:
            accent = SottoColor.slate
            title = "Idle"
            isAnimated = false
        }
    }
}

/// How one captured log line reads in the log viewer.
///
/// stdout is the ordinary voice of a service and stays in the calm body color; stderr is
/// the only signal the supervisor has that a child is unhappy, so it takes the coral the
/// rest of the app reserves for trouble. Kept here, with the other mappings, so the
/// decision is testable and is not respelled inside the view.
public struct LogStreamAppearance: Equatable, Sendable {
    /// The text color for the line.
    public let color: Color
    /// Whether the line is worth calling out (stderr).
    public let isNotable: Bool

    /// Derives the appearance for a captured stream.
    ///
    /// - Parameter stream: The stream the line arrived on.
    public init(for stream: ServiceLogStream) {
        switch stream {
        case .stdout:
            color = SottoColor.mint
            isNotable = false
        case .stderr:
            color = SottoColor.peach
            isNotable = true
        }
    }
}

/// How one service's level meter reads.
///
/// Color and motion come from `ServiceState`: running is a calm idle motion, starting a
/// synchronized pulse, stopped and failed are static. Amplitude comes from real CPU when
/// there is a reading, so a busy service and a wedged one no longer look identical; with
/// no reading the meter falls back to its state-derived motion.
public struct MeterAppearance: Equatable, Sendable {
    /// The bar color.
    public let color: Color
    /// Whether the bars move.
    public let isAnimated: Bool
    /// The measured load as 0...1 (one core saturated is 1), or nil when unmeasured.
    public let load: Double?

    /// Derives the meter appearance for a service state and, optionally, its CPU use.
    ///
    /// - Parameters:
    ///   - state: The service's lifecycle state.
    ///   - cpuPercent: Recent CPU use as a percentage of one core, or nil if unmeasured.
    ///     Values above 100 (multi-core) pin the meter rather than overflowing it.
    public init(for state: ServiceState, cpuPercent: Double? = nil) {
        switch state {
        case .running:
            color = SottoColor.teal
            isAnimated = true
        case .starting:
            color = SottoColor.amber
            isAnimated = true
        case .stopped:
            color = SottoColor.slate
            isAnimated = false
        case .failed:
            color = SottoColor.peach
            isAnimated = false
        case .heldByAutobump:
            // Waiting on purpose, not in trouble: amber without motion.
            color = SottoColor.amber
            isAnimated = false
        }
        load = cpuPercent.map { min(1, max(0, $0 / 100)) }
    }
}
