// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import Foundation

/// A one-glance summary of the whole service fleet, for the menu-bar icon.
///
/// The per-service `ServiceState` tells the operator how a single service is doing;
/// this aggregate is what the menu-bar icon reflects so trouble is visible without
/// opening the menu.
public enum SupervisorHealth: Sendable, Equatable {
    /// Nothing is running (every service stopped, or none managed yet).
    case idle
    /// Every managed service is running.
    case healthy
    /// Services are up but not all: a transient or partial state, nothing failed.
    case degraded
    /// At least one service has failed.
    case failed
}

public extension SupervisorHealth {
    /// Summarizes the whole fleet from each service's state.
    ///
    /// Precedence favors surfacing trouble: any failure makes the fleet `.failed`.
    /// Otherwise an all-running fleet is `.healthy`, an all-stopped one is `.idle`, and
    /// any in-between mix (starting, or only partly up) is `.degraded`. An empty fleet
    /// is `.idle`.
    ///
    /// - Parameter states: The current state of every managed service.
    /// - Returns: The aggregate fleet health.
    static func summarize(_ states: some Collection<ServiceState>) -> SupervisorHealth {
        if states.isEmpty {
            return .idle
        }
        if states.contains(.failed) {
            return .failed
        }
        if states.allSatisfy({ $0 == .running }) {
            return .healthy
        }
        if states.allSatisfy({ $0 == .stopped }) {
            return .idle
        }
        return .degraded
    }
}
