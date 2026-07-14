// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import AppKit
import Pairing
import SottoDesign
import SottoWorkspace
import Supervisor
import SwiftUI
import TransportClient

/// The window id for the pairing window opened from the panel or the workspace.
private let pairingWindowID = "pairing"
/// The window id for the main workspace window.
private let workspaceWindowID = "workspace"

/// The SOTTO macOS app: a regular Dock app with a main workspace window plus a menu-bar
/// companion.
///
/// The workspace window is where the user works (a three-column sidebar/list/detail). The
/// `MenuBarExtra` panel stays as the quick-glance status and fast controls, and can open
/// the workspace. Closing the window does not quit; the app persists in the menu bar (it is
/// still supervising services).
@main
struct SottoMenuBarApp: App {
    @NSApplicationDelegateAdaptor(AppDelegate.self) private var appDelegate
    @StateObject private var model = SupervisorModel()
    @StateObject private var pairing = PairingModel(connect: SottoMenuBarApp.makePairingDriver)

    init() {
        SottoFont.registerBundledFonts()
    }

    var body: some Scene {
        Window("SOTTO", id: workspaceWindowID) {
            WorkspaceContent(model: model, pairing: pairing)
        }
        .defaultSize(width: 1000, height: 680)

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
    @Sendable private static func makePairingDriver() async throws -> PairingDriver {
        let session = try await SidecarClient().connect()
        _ = try await session.hello(client: "mac-app", clientVersion: appVersion)
        return session
    }

    /// The app's marketing version for the `hello` handshake, from the bundle.
    private static var appVersion: String {
        Bundle.main.infoDictionary?["CFBundleShortVersionString"] as? String ?? "0.0.0-dev"
    }
}

/// Makes the app a regular Dock app and keeps it alive when the last window closes (the
/// menu-bar item persists, and the app is still supervising services).
final class AppDelegate: NSObject, NSApplicationDelegate {
    func applicationDidFinishLaunching(_: Notification) {
        NSApp.setActivationPolicy(.regular)
    }

    func applicationShouldTerminateAfterLastWindowClosed(_: NSApplication) -> Bool {
        false
    }
}

/// Binds `SupervisorModel` to the presentation-only `WorkspaceWindow` and opens the pairing
/// window. The one place the app model meets the workspace layer.
struct WorkspaceContent: View {
    @ObservedObject var model: SupervisorModel
    @ObservedObject var pairing: PairingModel
    @Environment(\.openWindow) private var openWindow

    var body: some View {
        WorkspaceWindow(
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
            }
        )
    }

    /// Resolves a raw service id back to a `ManagedService` and runs an async action on it.
    private func run(_ id: String, _ action: @escaping (ManagedService) async -> Void) {
        guard let service = model.services.first(where: { $0.rawValue == id }) else {
            return
        }
        Task { await action(service) }
    }
}

/// Binds `SupervisorModel` to the menu-bar `PanelView` and opens the pairing or workspace
/// windows.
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
            onOpenWorkspace: {
                openWindow(id: workspaceWindowID)
                NSApp.activate(ignoringOtherApps: true)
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
    }

    private func run(_ id: String, _ action: @escaping (ManagedService) async -> Void) {
        guard let service = model.services.first(where: { $0.rawValue == id }) else {
            return
        }
        Task { await action(service) }
    }
}
