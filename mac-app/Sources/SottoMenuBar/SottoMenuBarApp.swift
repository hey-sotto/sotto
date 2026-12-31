// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

import AppKit
import OrchestratorClient
import Pairing
import SottoDesign
import SottoWorkspace
import Supervisor
import SwiftUI
import TransportClient
import Updater

/// The window id for the pairing window opened from the panel or the workspace.
private let pairingWindowID = "pairing"
/// The window id for the main workspace window.
private let workspaceWindowID = "workspace"

/// The sotto macOS app: a regular Dock app with a main workspace window plus a menu-bar
/// companion.
///
/// The workspace window is where the user works (a three-column sidebar/list/detail). The
/// `MenuBarExtra` panel stays as the quick-glance status and fast controls, and can open
/// the workspace. Closing the window does not quit; the app persists in the menu bar (it is
/// still supervising services).
@main
struct SottoMenuBarApp: App {
    @NSApplicationDelegateAdaptor(AppDelegate.self) private var appDelegate
    @StateObject private var model = SupervisorModel(
        supervisor: SottoMenuBarApp.supervisor,
        engine: SottoMenuBarApp.engineStatusModel
    )
    @StateObject private var logs = ServiceLogsModel(source: SottoMenuBarApp.logStore)
    @StateObject private var pairing = PairingModel(connect: SottoMenuBarApp.makePairingDriver)
    @StateObject private var chats = ChatsModel(
        service: SottoMenuBarApp.makeChatsService(),
        servedModels: SottoMenuBarApp.servedModels
    )
    @StateObject private var projects = ProjectsModel(service: SottoMenuBarApp.makeProjectsService())
    @StateObject private var memories = MemoriesModel(service: SottoMenuBarApp.makeMemoriesService())
    @StateObject private var models = ModelsModel(
        service: SottoMenuBarApp.makeModelsService(),
        servedModels: SottoMenuBarApp.servedModels
    )
    @StateObject private var transcription = MacTranscriptionModel(
        preferences: SottoMenuBarApp.transcriptionPreferences,
        installer: RecognizerModelInstaller(),
        supervisor: AppRecognizerSupervisor(
            supervisor: SottoMenuBarApp.supervisor,
            configuration: { SottoMenuBarApp.settingsStore.load().serviceConfiguration }
        )
    )
    @StateObject private var settings = SettingsModel(
        store: SottoMenuBarApp.settingsStore,
        applier: AppSettingsApplier(
            supervisor: SottoMenuBarApp.supervisor,
            macTranscription: { SottoMenuBarApp.transcriptionPreferences.isEnabled }
        ),
        tools: SottoMenuBarApp.makeToolPolicyService(),
        searxng: NativeSearxngProbe()
    )
    @StateObject private var updates = UpdatesModel(
        service: LiveUpdater.makeService(),
        preferences: UserDefaultsUpdaterPreferences(),
        currentVersion: SottoMenuBarApp.appVersion,
        quit: { NSApplication.shared.terminate(nil) }
    )
    @StateObject private var onboarding = OnboardingModel(
        probe: NativeDependencyProbe.live(
            configuration: SottoMenuBarApp.settingsStore.load().serviceConfiguration
        ),
        store: UserDefaultsOnboardingStore(),
        choice: ModelChoiceModel.live(configuration: { UserDefaultsSettingsStore().load().serviceConfiguration })
    )
    @StateObject private var lock: LockController
    @StateObject private var devices = DevicesModel(service: SottoMenuBarApp.makeDevicesService())

    /// The one log store the whole app shares.
    ///
    /// The supervisor's runner writes into it and the workspace's viewer reads it, so it
    /// is one instance created before either. Persisted to `~/Library/Logs/SOTTO`.
    private static let logStore = ServiceLogStore(writer: RotatingFileLogWriter())

    /// Where the operator's settings live. One instance, so the launch configuration the
    /// supervisor starts with and the values Settings edits are the same values.
    private static let settingsStore = UserDefaultsSettingsStore()

    /// The owner's Mac transcription choices, shared by the switch and the settings applier.
    private static let transcriptionPreferences = UserDefaultsMacTranscriptionPreferences()

    /// The one feed of served models: Chats reports each reply's model and Models shows
    /// it as the model in use, so the two surfaces never disagree.
    private static let servedModels = ServedModels()

    /// The app's version and build, folded into each agent's plist so an update restarts a running
    /// agent rather than adopting one that fronts the old binary. Nil when the bundle has neither.
    private static let buildIdentity: String? = {
        let parts = ["CFBundleShortVersionString", "CFBundleVersion"].compactMap {
            Bundle.main.object(forInfoDictionaryKey: $0) as? String
        }
        return parts.isEmpty ? nil : parts.joined(separator: "|")
    }()

    /// The one supervisor the app drives, launched with the saved configuration.
    ///
    /// Shared with the settings applier: a save reconfigures the actor itself, and
    /// `SupervisorModel` is only a main-actor snapshot of it.
    private static let supervisor = Supervisor(
        specs: ServiceSpec.defaults(configuration: settingsStore.load().serviceConfiguration),
        runner: LaunchdServiceRunner(buildIdentity: buildIdentity), // durable launchd agents; app is their controller
        autobumpLock: AutobumpLock() // stand back from Ollama while engine autobump holds a lock
    )

    /// Compares the model engine with the version sotto is tested with. The pin comes from
    /// the bundled evaluation data, so a development build has none and shows no note.
    private static let engineStatusModel = EngineStatusModel(
        checker: EngineChecker(
            authority: settingsStore.load().serviceConfiguration.ollamaAuthority,
            pin: EnginePin.read()
        )
    )

    /// Where this Mac's orchestrator listens, from the saved settings.
    ///
    /// Read at launch, like the supervisor's specs: a port change reaches the services
    /// when they next start and this app's clients at the next launch.
    private static var endpoint: OrchestratorEndpoint {
        OrchestratorEndpoint.loopback(port: settingsStore.load().orchestratorPort)
    }

    init() {
        SottoFont.registerBundledFonts()
        // One lock controller, shared with the AppDelegate so the launch-time panic hotkey
        // and the menu-bar panel drive the same instance (and the panel reflects a hotkey
        // lock). Built here rather than as a property default so the delegate can capture it.
        let controller = LockController(control: HTTPLockControl(baseURL: Self.endpoint.baseURL))
        _lock = StateObject(wrappedValue: controller)
        AppDelegate.lockController = controller
    }

    var body: some Scene {
        Window("sotto", id: workspaceWindowID) {
            WorkspaceContent(
                model: model,
                pairing: pairing,
                chats: chats,
                projects: projects,
                memories: memories,
                models: models,
                transcription: transcription,
                logs: logs,
                settings: settings,
                updates: updates,
                onboarding: onboarding,
                devices: devices
            )
        }
        .defaultSize(width: 1000, height: 680)

        MenuBarExtra {
            PanelContent(model: model, pairing: pairing, lock: lock)
        } label: {
            // The update loop hangs off the menu-bar item rather than the window: the
            // workspace can be closed for days while sotto keeps supervising services,
            // and the daily check has to outlive it.
            WaveformGlyph(health: model.health, barCount: 5, tint: .primary)
                .task { await updates.runAutomaticChecks() }
                // Before any service starts, so the first plist write keeps a found URL.
                .task { await settings.detectSearxng() }
                .task { await transcription.resume() }
        }
        .menuBarExtraStyle(.window)

        Window("Pair a device", id: pairingWindowID) {
            PairingView(model: pairing)
        }
        .windowResizability(.contentSize)

        Settings {
            // The same surface the workspace's Settings section shows, so Cmd-, and the
            // sidebar are one screen rather than two that drift.
            SettingsPane(model: settings, updates: updates)
                .frame(width: 640, height: 560)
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
            client: OrchestratorClient(endpoint: endpoint, peer: SidecarPeerIdentity(clientVersion: appVersion))
        )
    }

    /// Builds the live Projects data-plane seam.
    ///
    /// A second client instance rather than a shared one: each is a small actor over the
    /// same loopback endpoint and the same peer provider, and sharing would only couple
    /// two independent surfaces through one actor's serialization.
    private static func makeProjectsService() -> ProjectsService {
        OrchestratorProjectsService(
            client: OrchestratorClient(endpoint: endpoint, peer: SidecarPeerIdentity(clientVersion: appVersion))
        )
    }

    /// Builds the live Memory data-plane seam.
    ///
    /// Its own client for the same reason Projects has one: each is a small actor over
    /// the same loopback endpoint and the same peer provider, and sharing would only
    /// couple independent surfaces through one actor's serialization.
    private static func makeMemoriesService() -> MemoriesService {
        OrchestratorMemoriesService(
            client: OrchestratorClient(endpoint: endpoint, peer: SidecarPeerIdentity(clientVersion: appVersion))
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
            client: OrchestratorClient(endpoint: endpoint, peer: SidecarPeerIdentity(clientVersion: appVersion))
        )
    }

    /// Builds the live Tools seam behind the Settings tool toggles.
    ///
    /// Its own client for the same reason the other surfaces have one: each is a small
    /// actor over the same loopback endpoint and the same peer provider.
    private static func makeToolPolicyService() -> ToolPolicyService {
        OrchestratorToolPolicyService(
            client: OrchestratorClient(endpoint: endpoint, peer: SidecarPeerIdentity(clientVersion: appVersion))
        )
    }

    /// Builds the live Devices trust-store seam.
    ///
    /// Unlike the other four, this one is control plane rather than data plane: the
    /// trust store lives in the sidecar, not in the orchestrator, so it rides the same
    /// local socket pairing does rather than an HTTP client.
    private static func makeDevicesService() -> DevicesService {
        SidecarDevicesService(connect: SottoMenuBarApp.makeTrustDriver)
    }

    /// Opens the control socket, greets the sidecar, and returns a live trust driver.
    @Sendable private static func makeTrustDriver() async throws -> TrustDriver {
        let session = try await SidecarClient().connect()
        _ = try await session.hello(client: "mac-app", clientVersion: appVersion)
        return session
    }

    /// The app's marketing version for the `hello` handshake, from the bundle.
    private static var appVersion: String {
        Bundle.main.infoDictionary?["CFBundleShortVersionString"] as? String ?? "0.0.0-dev"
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
    @ObservedObject var transcription: MacTranscriptionModel
    @ObservedObject var logs: ServiceLogsModel
    @ObservedObject var settings: SettingsModel
    @ObservedObject var updates: UpdatesModel
    @ObservedObject var onboarding: OnboardingModel
    @ObservedObject var devices: DevicesModel
    @Environment(\.openWindow) private var openWindow

    var body: some View {
        WorkspaceWindow(
            health: model.health,
            services: model.services.map { service in
                PanelService(
                    id: service.rawValue,
                    name: service.displayName,
                    state: model.state(of: service),
                    telemetry: model.telemetry(of: service),
                    isExternal: model.isExternal(of: service),
                    engine: model.engineStatus(of: service)
                )
            },
            chats: chats,
            projects: projects,
            memories: memories,
            models: models,
            transcription: transcription,
            logs: logs,
            settings: settings,
            updates: updates,
            onboarding: onboarding,
            devices: devices,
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
    /// later (via "Open sotto"); we only honor the preference at the initial launch.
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
        // Through the store rather than the raw key, so the preference has one reader.
        if !UserDefaultsSettingsStore().load().openWindowAtLaunch {
            DispatchQueue.main.async { [weak window] in
                window?.close()
            }
        }
    }
}

private extension NSColor {
    /// The sotto near-black canvas (`#0B0D10`) as an AppKit color for the window background.
    static let sottoSurface0 = NSColor(srgbRed: 11 / 255, green: 13 / 255, blue: 16 / 255, alpha: 1)
}

/// Binds `SupervisorModel` to the menu-bar `PanelView` and opens the pairing or workspace
/// windows.
struct PanelContent: View {
    @ObservedObject var model: SupervisorModel
    @ObservedObject var pairing: PairingModel
    @ObservedObject var lock: LockController
    @Environment(\.openWindow) private var openWindow

    var body: some View {
        PanelView(
            health: model.health,
            services: model.services.map { service in
                PanelService(
                    id: service.rawValue,
                    name: service.displayName,
                    state: model.state(of: service),
                    telemetry: model.telemetry(of: service),
                    isExternal: model.isExternal(of: service)
                )
            },
            isLocked: lock.state == .locked,
            isBusy: lock.isBusy,
            lockError: lock.lastError,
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
            onLock: { Task { await lock.lock() } },
            onUnlock: { key in Task { await lock.unlock(key: key) } },
            onQuit: { NSApplication.shared.terminate(nil) }
        )
        // Re-read the lock state each time the panel opens, so a lock triggered by the
        // global hotkey or an OS panic script shows here without waiting for an action.
        .task { await lock.refresh() }
    }

    private func run(_ id: String, _ action: @escaping (ManagedService) async -> Void) {
        guard let service = model.services.first(where: { $0.rawValue == id }) else {
            return
        }
        Task { await action(service) }
    }
}
