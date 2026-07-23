// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import AppKit
import OrchestratorClient
import Pairing
import ServiceManagement
import SottoDesign
import SottoWorkspace
import Supervisor
import SwiftUI
import TransportClient

/// The window id for the pairing window opened from the panel or the workspace.
private let pairingWindowID = "pairing"
/// The window id for the main workspace window.
private let workspaceWindowID = "workspace"
/// The user preference key for whether the workspace window opens automatically at launch.
private let openWindowAtLaunchKey = "openWindowAtLaunch"
/// The user preference key for whether SOTTO launches automatically at login.
private let startAtLoginKey = "startAtLogin"

/// The Sotto macOS app: a regular Dock app with a main workspace window plus a menu-bar
/// companion.
///
/// The workspace window is where the user works (a three-column sidebar/list/detail). The
/// `MenuBarExtra` panel stays as the quick-glance status and fast controls, and can open
/// the workspace. Closing the window does not quit; the app persists in the menu bar (it is
/// still supervising services).
@main
struct SottoMenuBarApp: App {
    @NSApplicationDelegateAdaptor(AppDelegate.self) private var appDelegate
    @StateObject private var model = SupervisorModel(supervisor: Supervisor(
        runner: ProcessServiceRunner(logSink: SottoMenuBarApp.logStore)
    ))
    @StateObject private var logs = ServiceLogsModel(source: SottoMenuBarApp.logStore)
    @StateObject private var pairing = PairingModel(connect: SottoMenuBarApp.makePairingDriver)
    @StateObject private var chats = ChatsModel(service: SottoMenuBarApp.makeChatsService())
    @StateObject private var projects = ProjectsModel(service: SottoMenuBarApp.makeProjectsService())
    @StateObject private var memories = MemoriesModel(service: SottoMenuBarApp.makeMemoriesService())
    @StateObject private var models = ModelsModel(service: SottoMenuBarApp.makeModelsService())

    /// The one log store the whole app shares.
    ///
    /// The supervisor's process runner writes into it and the workspace's viewer reads
    /// out of it, so it has to be a single instance created before either. Persisted to
    /// `~/Library/Logs/SOTTO`, where an operator (and Console.app) already looks.
    private static let logStore = ServiceLogStore(writer: RotatingFileLogWriter())

    init() {
        SottoFont.registerBundledFonts()
    }

    var body: some Scene {
        Window("Sotto", id: workspaceWindowID) {
            WorkspaceContent(
                model: model,
                pairing: pairing,
                chats: chats,
                projects: projects,
                memories: memories,
                models: models,
                logs: logs
            )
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

        Settings {
            SettingsView()
        }
    }

    /// Opens the control socket, greets the sidecar, and returns a live pairing driver.
    @Sendable private static func makePairingDriver() async throws -> PairingDriver {
        let session = try await SidecarClient().connect()
        _ = try await session.hello(client: "mac-app", clientVersion: appVersion)
        return session
    }

    /// Builds the live Chats data-plane seam.
    ///
    /// The orchestrator runs on this same Mac, so the client talks to its loopback
    /// port; the identity stamped in `X-Sotto-Peer` is the Mac's own EndpointId, read
    /// from the local sidecar on first use (see `OrchestratorClient`). Nothing here
    /// touches the network at launch: the first request is what resolves the identity.
    private static func makeChatsService() -> ChatsService {
        OrchestratorChatsService(
            client: OrchestratorClient(peer: SidecarPeerIdentity(clientVersion: appVersion))
        )
    }

    /// Builds the live Projects data-plane seam.
    ///
    /// A second client instance rather than a shared one: each is a small actor over the
    /// same loopback endpoint and the same peer provider, and sharing would only couple
    /// two independent surfaces through one actor's serialization.
    private static func makeProjectsService() -> ProjectsService {
        OrchestratorProjectsService(
            client: OrchestratorClient(peer: SidecarPeerIdentity(clientVersion: appVersion))
        )
    }

    /// Builds the live Memory data-plane seam.
    ///
    /// Its own client for the same reason Projects has one: each is a small actor over
    /// the same loopback endpoint and the same peer provider, and sharing would only
    /// couple independent surfaces through one actor's serialization.
    private static func makeMemoriesService() -> MemoriesService {
        OrchestratorMemoriesService(
            client: OrchestratorClient(peer: SidecarPeerIdentity(clientVersion: appVersion))
        )
    }

    /// Builds the live Models management seam.
    ///
    /// Its own client for the same reason Memory has one: each is a small actor over
    /// the same loopback endpoint and the same peer provider, and sharing would only
    /// couple independent surfaces through one actor's serialization. It matters more
    /// here than elsewhere: a model download holds one request open for minutes.
    private static func makeModelsService() -> ModelsService {
        OrchestratorModelsService(
            client: OrchestratorClient(peer: SidecarPeerIdentity(clientVersion: appVersion))
        )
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
        // Closing the workspace window when "open at launch" is off is handled from the
        // window's own content (WindowConfigurator), which acts on the real window rather
        // than guessing it by title (the title is the section name, not a fixed string).
    }

    func applicationShouldTerminateAfterLastWindowClosed(_: NSApplication) -> Bool {
        false
    }
}

/// The app settings window (Cmd-,): launch and window-at-launch preferences.
///
/// The two toggles are linked: opening the window at launch requires SOTTO to start at
/// login, so turning the window one on turns the login one on, and turning login off
/// turns the window one off. Both can be off (SOTTO stays out of the way until opened).
struct SettingsView: View {
    @AppStorage(openWindowAtLaunchKey) private var openWindowAtLaunch = true
    @AppStorage(startAtLoginKey) private var startAtLogin = false

    var body: some View {
        VStack(spacing: 18) {
            row("Start Sotto when I log in", isOn: $startAtLogin)
            row("Open the main window at launch", isOn: $openWindowAtLaunch)
        }
        .padding(24)
        .frame(width: 420, alignment: .top)
        .background(SottoColor.surface0)
        .preferredColorScheme(.dark)
        .onChange(of: openWindowAtLaunch) { _, newValue in
            if newValue {
                startAtLogin = true
            }
        }
        .onChange(of: startAtLogin) { _, newValue in
            updateLoginItem(enabled: newValue)
            if !newValue {
                openWindowAtLaunch = false
            }
        }
    }

    /// One setting row: the label on the left, the switch pushed to the right.
    private func row(_ title: String, isOn: Binding<Bool>) -> some View {
        HStack {
            Text(title)
                .font(SottoFont.body(size: 13))
                .foregroundStyle(SottoColor.mint)
            Spacer()
            Toggle("", isOn: isOn)
                .labelsHidden()
                .toggleStyle(.switch)
                .tint(SottoColor.amber)
        }
    }

    /// Registers or unregisters SOTTO as a login item. Best effort: registration needs a
    /// properly located and signed app bundle, so it can fail during local development.
    private func updateLoginItem(enabled: Bool) {
        do {
            if enabled, SMAppService.mainApp.status != .enabled {
                try SMAppService.mainApp.register()
            } else if !enabled, SMAppService.mainApp.status == .enabled {
                try SMAppService.mainApp.unregister()
            }
        } catch {
            NSLog("SOTTO: could not update the login item: \(error.localizedDescription)")
        }
    }
}

/// Binds `SupervisorModel` to the presentation-only `WorkspaceWindow` and opens the pairing
/// window. The one place the app model meets the workspace layer.
struct WorkspaceContent: View {
    @ObservedObject var model: SupervisorModel
    @ObservedObject var pairing: PairingModel
    @ObservedObject var chats: ChatsModel
    @ObservedObject var projects: ProjectsModel
    @ObservedObject var memories: MemoriesModel
    @ObservedObject var models: ModelsModel
    @ObservedObject var logs: ServiceLogsModel
    @Environment(\.openWindow) private var openWindow

    var body: some View {
        WorkspaceWindow(
            health: model.health,
            services: model.services.map { service in
                PanelService(
                    id: service.rawValue,
                    name: service.displayName,
                    state: model.state(of: service),
                    telemetry: model.telemetry(of: service)
                )
            },
            chats: chats,
            projects: projects,
            memories: memories,
            models: models,
            logs: logs,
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
        .background(WindowConfigurator())
    }

    /// Resolves a raw service id back to a `ManagedService` and runs an async action on it.
    private func run(_ id: String, _ action: @escaping (ManagedService) async -> Void) {
        guard let service = model.services.first(where: { $0.rawValue == id }) else {
            return
        }
        Task { await action(service) }
    }
}

/// Configures the workspace window from its own content: sets the near-black window background, and
/// at first launch closes the window if the user turned "open the main window at launch"
/// off (acting on the real window, not one guessed by title).
private struct WindowConfigurator: NSViewRepresentable {
    func makeNSView(context _: Context) -> NSView {
        WindowConfiguringView()
    }

    func updateNSView(_: NSView, context _: Context) {}
}

private final class WindowConfiguringView: NSView {
    /// Whether the launch preference has been applied once. The window can be reopened
    /// later (via "Open Sotto"); we only honor the preference at the initial launch.
    private static var didApplyLaunchPreference = false

    override func viewDidMoveToWindow() {
        super.viewDidMoveToWindow()
        guard let window else {
            return
        }
        window.backgroundColor = .sottoSurface0
        window.isOpaque = true

        guard !Self.didApplyLaunchPreference else {
            return
        }
        Self.didApplyLaunchPreference = true
        let openAtLaunch = UserDefaults.standard.object(forKey: openWindowAtLaunchKey) as? Bool ?? true
        if !openAtLaunch {
            DispatchQueue.main.async { [weak window] in
                window?.close()
            }
        }
    }
}

private extension NSColor {
    /// The Sotto near-black canvas (`#0B0D10`) as an AppKit color for the window background.
    static let sottoSurface0 = NSColor(srgbRed: 11 / 255, green: 13 / 255, blue: 16 / 255, alpha: 1)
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
                PanelService(
                    id: service.rawValue,
                    name: service.displayName,
                    state: model.state(of: service),
                    telemetry: model.telemetry(of: service)
                )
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
