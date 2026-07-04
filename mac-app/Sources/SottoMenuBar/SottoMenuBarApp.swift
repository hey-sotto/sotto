// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import Supervisor
import SwiftUI

/// The SOTTO macOS menu-bar supervisor.
///
/// A `MenuBarExtra`-only app (no dock icon, no main window) that supervises the Mac's
/// native services and holds the transport link open. The menu renders a live status
/// snapshot from `SupervisorModel`, offers per-service start/stop/restart controls, and
/// the status-item icon reflects the aggregate fleet health so trouble is visible
/// without opening the menu.
@main
struct SottoMenuBarApp: App {
    @StateObject private var model = SupervisorModel()

    var body: some Scene {
        MenuBarExtra {
            MenuContent(model: model)
        } label: {
            Image(systemName: model.health.symbolName)
        }
        .menuBarExtraStyle(.menu)
    }
}

/// The status menu shown from the status item.
struct MenuContent: View {
    @ObservedObject var model: SupervisorModel

    var body: some View {
        Text("SOTTO supervisor")
            .font(.headline)

        Divider()

        ForEach(model.services, id: \.self) { service in
            let state = model.state(of: service)
            Menu {
                Button("Start") { Task { await model.start(service) } }
                    .disabled(state == .running || state == .starting)
                Button("Stop") { Task { await model.stop(service) } }
                    .disabled(state == .stopped)
                Button("Restart") { Task { await model.restart(service) } }
            } label: {
                Label(
                    "\(service.displayName): \(state.label)",
                    systemImage: state.symbolName
                )
            }
        }

        Divider()

        Button("Start all") {
            Task { await model.startAll() }
        }
        Button("Stop all") {
            Task { await model.stopAll() }
        }
        Button("Refresh") {
            Task { await model.refresh() }
        }

        Divider()

        Button("Quit SOTTO") {
            NSApplication.shared.terminate(nil)
        }
        .keyboardShortcut("q")
    }
}

private extension ServiceState {
    /// The SF Symbol that stands in for this state in the menu.
    var symbolName: String {
        switch self {
        case .stopped: "stop.circle"
        case .starting: "arrow.triangle.2.circlepath"
        case .running: "checkmark.circle.fill"
        case .failed: "exclamationmark.triangle.fill"
        }
    }
}

private extension SupervisorHealth {
    /// The SF Symbol the menu-bar icon shows for this aggregate health.
    ///
    /// Healthy and idle keep the waveform identity (present vs. quiet); degraded and
    /// failed swap to alert glyphs so a problem reads at a glance from the menu bar.
    var symbolName: String {
        switch self {
        case .healthy: "waveform"
        case .idle: "waveform.slash"
        case .degraded: "exclamationmark.triangle.fill"
        case .failed: "xmark.octagon.fill"
        }
    }
}
