// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import SottoDesign
import Supervisor
import SwiftUI

/// The main workspace window: a sidebar plus a branded main area.
///
/// Presentation only for the supervisor half: the health and services arrive as values
/// and every action is an injected closure the executable wires to `SupervisorModel`, so
/// this previews with no supervisor. Services, Chats, Projects, Memory, and Models are
/// the real sections (a list plus a detail each); the remaining two are branded
/// placeholders centered in the main area until their own sub-projects land.
///
/// Chats, Projects, Memory, and Models arrive as optional models rather than as closures: they
/// are stateful surfaces (a list, a transcript or an editor, one write at a time) and
/// flattening that into a closure wall would only move the state somewhere less honest.
/// Passing nil keeps the branded placeholder, which is what a preview with no
/// orchestrator wants.
public struct WorkspaceWindow: View {
    private let health: SupervisorHealth
    private let services: [PanelService]
    private let chats: ChatsModel?
    private let projects: ProjectsModel?
    private let memories: MemoriesModel?
    private let models: ModelsModel?
    private let logs: ServiceLogsModel?
    private let settings: SettingsModel?
    private let onboarding: OnboardingModel?
    private let onStart: (String) -> Void
    private let onStop: (String) -> Void
    private let onRestart: (String) -> Void
    private let onStartAll: () -> Void
    private let onRefresh: () -> Void
    private let onPair: () -> Void

    @State private var section: SidebarItem = .services
    @State private var selectedServiceID: String?

    /// Creates the window. See the property docs for each closure's role.
    public init(
        health: SupervisorHealth,
        services: [PanelService],
        chats: ChatsModel? = nil,
        projects: ProjectsModel? = nil,
        memories: MemoriesModel? = nil,
        models: ModelsModel? = nil,
        logs: ServiceLogsModel? = nil,
        settings: SettingsModel? = nil,
        onboarding: OnboardingModel? = nil,
        onStart: @escaping (String) -> Void,
        onStop: @escaping (String) -> Void,
        onRestart: @escaping (String) -> Void,
        onStartAll: @escaping () -> Void,
        onRefresh: @escaping () -> Void,
        onPair: @escaping () -> Void
    ) {
        self.health = health
        self.services = services
        self.chats = chats
        self.projects = projects
        self.memories = memories
        self.models = models
        self.logs = logs
        self.settings = settings
        self.onboarding = onboarding
        self.onStart = onStart
        self.onStop = onStop
        self.onRestart = onRestart
        self.onStartAll = onStartAll
        self.onRefresh = onRefresh
        self.onPair = onPair
    }

    public var body: some View {
        // The first run is a sheet over the window rather than its own scene: it is
        // about this Mac, and it ends on "start the services", which is right here. It
        // is applied as a modifier so the presenter can observe the model; a window that
        // only held it would not redraw when the walkthrough opened or closed.
        if let onboarding, let settings {
            workspace.modifier(OnboardingPresenter(
                onboarding: onboarding,
                settings: settings,
                onPair: onPair
            ))
        } else {
            workspace
        }
    }

    private var workspace: some View {
        NavigationSplitView {
            WorkspaceSidebar(selection: $section, health: health)
                .navigationSplitViewColumnWidth(min: 210, ideal: 230, max: 280)
                .sottoReadingOrder(.navigation)
        } detail: {
            mainArea
                .sottoReadingOrder(.detail)
                .navigationTitle(section.title)
                .toolbar { toolbar }
                .toolbarBackground(SottoColor.surface0, for: .windowToolbar)
                .toolbarBackground(.visible, for: .windowToolbar)
        }
        // Force the brand amber for selection and controls, overriding the system accent.
        .tint(SottoColor.amber)
        .preferredColorScheme(.dark)
        .frame(minWidth: 860, minHeight: 560)
    }

    /// The area beside the sidebar. Services is a two-pane (list plus detail); the other
    /// sections are branded placeholders centered in the whole area.
    @ViewBuilder private var mainArea: some View {
        switch section {
        case .services:
            servicesPane
        case .chats where chats != nil:
            // Force-unwrap-free: the `where` above is the guard, and a `if let` here
            // would need a computed binding inside a `switch` arm.
            chats.map { ChatsPane(model: $0) }
        case .projects where projects != nil:
            projects.map { ProjectsPane(model: $0) }
        case .memory where memories != nil:
            memories.map { MemoriesPane(model: $0) }
        case .models where models != nil:
            models.map { ModelsPane(model: $0) }
        case .settings where settings != nil:
            settings.map { model in
                SettingsPane(model: model, onRunSetupAgain: onboarding.map { walkthrough in
                    { Task { await walkthrough.reopen() } }
                })
            }
        default:
            placeholder(for: section)
        }
    }

    private var servicesPane: some View {
        HStack(spacing: 0) {
            ScrollView {
                VStack(spacing: 2) {
                    ForEach(services) { service in
                        serviceRow(service)
                    }
                }
                .padding(8)
            }
            .frame(width: 300)
            .background(SottoColor.surface0)
            // Which service is selected, then the service itself. VoiceOver would otherwise
            // read the two columns in layout order, which is the same thing by luck here and
            // not by statement.
            .sottoReadingOrder(.list)
            Divider().overlay(SottoColor.slateDim.opacity(0.4))
            servicesDetail
                .frame(maxWidth: .infinity)
                .sottoReadingOrder(.detail)
        }
        .background(SottoColor.surface0)
        // The viewer follows the selection rather than owning it: the services list is
        // the only thing that decides which service is on screen.
        .onAppear { logs?.show(serviceID: selectedServiceID) }
        .onChange(of: selectedServiceID) { _, id in logs?.show(serviceID: id) }
    }

    private func serviceRow(_ service: PanelService) -> some View {
        let isSelected = selectedServiceID == service.id
        return Button {
            selectedServiceID = service.id
        } label: {
            ServiceListRow(service: service)
                .padding(.horizontal, 10)
                .padding(.vertical, 5)
                .frame(maxWidth: .infinity, alignment: .leading)
                .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .background(
            RoundedRectangle(cornerRadius: 7, style: .continuous)
                .fill(isSelected ? SottoColor.amber.opacity(0.3) : Color.clear)
        )
        .accessibilityAddTraits(isSelected ? [.isSelected] : [])
    }

    @ViewBuilder private var servicesDetail: some View {
        if let selected = services.first(where: { $0.id == selectedServiceID }) {
            ServiceDetail(
                service: selected,
                logs: logs,
                onStart: { onStart(selected.id) },
                onStop: { onStop(selected.id) },
                onRestart: { onRestart(selected.id) }
            )
        } else {
            ServicesOverview(health: health, services: services)
        }
    }

    @ViewBuilder private func placeholder(for item: SidebarItem) -> some View {
        switch item {
        case .chats:
            SectionPlaceholder(
                systemImage: item.systemImage,
                title: item.title,
                blurb: "Your conversations with Sotto will live here."
            )
        case .projects:
            SectionPlaceholder(
                systemImage: item.systemImage,
                title: item.title,
                blurb: "Group related chats and context into projects."
            )
        case .memory:
            SectionPlaceholder(
                systemImage: item.systemImage,
                title: item.title,
                blurb: "What Sotto remembers across conversations."
            )
        case .models:
            SectionPlaceholder(
                systemImage: item.systemImage,
                title: item.title,
                blurb: "Which model the brain runs, and what else is installed."
            )
        case .devices:
            SectionPlaceholder(
                systemImage: item.systemImage,
                title: item.title,
                blurb: "Pair your phone to talk to this Mac.",
                action: (title: "Pair a device", run: onPair)
            )
        case .settings:
            SectionPlaceholder(
                systemImage: item.systemImage,
                title: item.title,
                blurb: "Ports, tools, and permissions."
            )
        case .services:
            EmptyView()
        }
    }

    @ToolbarContentBuilder private var toolbar: some ToolbarContent {
        switch section {
        case .services:
            if selectedServiceID != nil {
                ToolbarItem(placement: .primaryAction) {
                    Button("Overview", systemImage: "info.circle") {
                        selectedServiceID = nil
                    }
                }
            }
            ToolbarItem(placement: .primaryAction) {
                Button("Start all", systemImage: "play.fill", action: onStartAll)
            }
            ToolbarItem(placement: .primaryAction) {
                Button("Refresh", systemImage: "arrow.clockwise", action: onRefresh)
            }
        case .chats:
            if let chats {
                ToolbarItem(placement: .primaryAction) {
                    Button("New chat", systemImage: "square.and.pencil", action: chats.startNewChat)
                }
            }
        case .projects:
            if let projects {
                ToolbarItem(placement: .primaryAction) {
                    Button("Refresh", systemImage: "arrow.clockwise") {
                        Task { await projects.load() }
                    }
                }
            }
        case .memory:
            if let memories {
                ToolbarItem(placement: .primaryAction) {
                    Button("Refresh", systemImage: "arrow.clockwise") {
                        Task { await memories.load() }
                    }
                }
            }
        case .models:
            if let models {
                ToolbarItem(placement: .primaryAction) {
                    Button("Refresh", systemImage: "arrow.clockwise") {
                        Task { await models.load() }
                    }
                }
            }
        case .devices:
            ToolbarItem(placement: .primaryAction) {
                Button("Pair a device", systemImage: "plus", action: onPair)
            }
        default:
            ToolbarItem(placement: .primaryAction) { EmptyView() }
        }
    }
}

/// Presents the first-run walkthrough over whatever it is applied to.
///
/// Its own modifier so it can observe the model: presentation is the model's state, and
/// a window holding it as a plain value would not redraw when the walkthrough opens.
/// Dismissing the sheet from the corner is a skip, which is what the model records.
private struct OnboardingPresenter: ViewModifier {
    @ObservedObject var onboarding: OnboardingModel
    let settings: SettingsModel
    let onPair: () -> Void

    func body(content: Content) -> some View {
        content
            .sheet(isPresented: Binding(
                get: { onboarding.isPresented },
                set: { isPresented in
                    if !isPresented {
                        onboarding.skip()
                    }
                }
            )) {
                OnboardingView(onboarding: onboarding, settings: settings, onPair: onPair)
            }
            .task {
                await onboarding.start()
            }
    }
}

#Preview {
    WorkspaceWindow(
        health: .healthy,
        services: [
            PanelService(id: "ollama", name: "Model engine (Ollama)", state: .running),
            PanelService(id: "parakeet", name: "Speech to text (Parakeet)", state: .running),
            PanelService(id: "kokoro", name: "Text to speech (Kokoro)", state: .starting),
            PanelService(id: "orchestrator", name: "Orchestrator", state: .running),
            PanelService(id: "sidecar", name: "Transport (sidecar)", state: .stopped),
        ],
        onStart: { _ in }, onStop: { _ in }, onRestart: { _ in },
        onStartAll: {}, onRefresh: {}, onPair: {}
    )
    .frame(width: 1000, height: 680)
}
