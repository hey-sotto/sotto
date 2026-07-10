// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import Pairing
import SottoDesign
import Supervisor
import SwiftUI
import TransportClient

/// The window id for the pairing window opened from the panel.
private let pairingWindowID = "pairing"

/// The SOTTO macOS menu-bar supervisor.
///
/// A `MenuBarExtra`-only app (no dock icon, no main window) that supervises the Mac's
/// native services and holds the transport link open. The status-item icon is the living
/// waveform glyph (aggregate fleet health at a glance); clicking it drops the branded
/// panel with per-service channel meters and controls. "Pair a device" opens the QR + SAS
/// pairing window.
@main
struct SottoMenuBarApp: App {
    @StateObject private var model = SupervisorModel()
    @StateObject private var pairing = PairingModel(connect: SottoMenuBarApp.makePairingDriver)

    init() {
        SottoFont.registerBundledFonts()
    }

    var body: some Scene {
        MenuBarExtra {
            PanelContent(model: model, pairing: pairing)
        } label: {
            WaveformGlyph(health: model.health, barCount: 5, tint: .primary)
        }
        .menuBarExtraStyle(.window)

        Window("Pair a device", id: pairingWindowID) {
            PairingView(model: pairing)
        }
        .windowResizability(.contentSize)
    }

    /// Opens the control socket, greets the sidecar, and returns a live pairing driver.
    ///
    /// The default socket path is the per-user Mac path (transport.md section 2.2).
    @Sendable private static func makePairingDriver() async throws -> PairingDriver {
        let session = try await SidecarClient().connect()
        _ = try await session.hello(client: "mac-app", clientVersion: appVersion)
        return session
    }

    /// The app's marketing version for the `hello` handshake, read from the bundle so the
    /// packaged app reports its real `CFBundleShortVersionString`; falls back to a clear
    /// sentinel when run unbundled during development.
    private static var appVersion: String {
        Bundle.main.infoDictionary?["CFBundleShortVersionString"] as? String ?? "0.0.0-dev"
    }
}

/// Binds `SupervisorModel` to the presentation-only `PanelView` and opens the pairing
/// window. This is the one place the app model meets the design layer.
struct PanelContent: View {
    @ObservedObject var model: SupervisorModel
    @ObservedObject var pairing: PairingModel
    @Environment(\.openWindow) private var openWindow

    var body: some View {
        PanelView(
            health: model.health,
            services: model.services.map { service in
                PanelService(id: service.rawValue, name: service.displayName, state: model.state(of: service))
            },
            onStart: { id in run(id) { await model.start($0) } },
            onStop: { id in run(id) { await model.stop($0) } },
            onRestart: { id in run(id) { await model.restart($0) } },
            onStartAll: { Task { await model.startAll() } },
            onRefresh: { Task { await model.refresh() } },
            onPair: {
                openWindow(id: pairingWindowID)
                pairing.begin()
            },
            onQuit: { NSApplication.shared.terminate(nil) }
        )
        // Keep the panel's system-drawn controls dark to match the branded surface,
        // consistent with the pairing window's fixed dark scheme.
        .preferredColorScheme(.dark)
    }

    /// Resolves a raw service id back to a `ManagedService` and runs an async action on it.
    private func run(_ id: String, _ action: @escaping (ManagedService) async -> Void) {
        guard let service = model.services.first(where: { $0.rawValue == id }) else {
            return
        }
        Task { await action(service) }
    }
}
