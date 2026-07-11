// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import SottoDesign
import Supervisor
import SwiftUI

/// The main workspace window: a three-column NavigationSplitView (sidebar, list, detail).
///
/// Presentation only. The health and services arrive as values and every action is an
/// injected closure the executable wires to `SupervisorModel`, so this previews with no
/// supervisor. Services is the real reference section (list + detail); the other five
/// sections are branded placeholders until their own sub-projects land.
public struct WorkspaceWindow: View {
    private let health: SupervisorHealth
    private let services: [PanelService]
    private let onStart: (String) -> Void
    private let onStop: (String) -> Void
    private let onRestart: (String) -> Void
    private let onRefresh: () -> Void
    private let onPair: () -> Void

    @State private var section: SidebarItem = .services
    @State private var selectedServiceID: String?

    /// Creates the window. See the property docs for each closure's role.
    public init(
        health: SupervisorHealth,
        services: [PanelService],
        onStart: @escaping (String) -> Void,
        onStop: @escaping (String) -> Void,
        onRestart: @escaping (String) -> Void,
        onRefresh: @escaping () -> Void,
        onPair: @escaping () -> Void
    ) {
        self.health = health
        self.services = services
        self.onStart = onStart
        self.onStop = onStop
        self.onRestart = onRestart
        self.onRefresh = onRefresh
        self.onPair = onPair
    }

    public var body: some View {
        NavigationSplitView {
            WorkspaceSidebar(selection: $section, health: health)
                .navigationSplitViewColumnWidth(min: 190, ideal: 210, max: 260)
        } content: {
            middle
                .navigationSplitViewColumnWidth(min: 240, ideal: 280, max: 360)
        } detail: {
            detail
        }
        .toolbar { toolbar }
        .preferredColorScheme(.dark)
        .frame(minWidth: 860, minHeight: 560)
    }

    @ViewBuilder private var middle: some View {
        switch section {
        case .services:
            List(selection: $selectedServiceID) {
                ForEach(services) { service in
                    ServiceListRow(service: service)
                }
            }
            .listStyle(.inset)
            .scrollContentBackground(.hidden)
            .background(SottoColor.surface0)
            .navigationTitle("Services")
        default:
            placeholder(for: section)
                .navigationTitle(section.title)
        }
    }

    @ViewBuilder private var detail: some View {
        switch section {
        case .services:
            if let selected = services.first(where: { $0.id == selectedServiceID }) {
                ServiceDetail(
                    service: selected,
                    onStart: { onStart(selected.id) },
                    onStop: { onStop(selected.id) },
                    onRestart: { onRestart(selected.id) }
                )
            } else {
                WorkspacePrompt("Select a service.")
            }
        default:
            SottoColor.surface0
        }
    }

    @ViewBuilder private func placeholder(for item: SidebarItem) -> some View {
        switch item {
        case .chats:
            SectionPlaceholder(
                systemImage: item.systemImage,
                title: item.title,
                blurb: "Your conversations with SOTTO will live here."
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
                blurb: "What SOTTO remembers across conversations."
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
                blurb: "Models, ports, tools, and permissions."
            )
        case .services:
            EmptyView()
        }
    }

    @ToolbarContentBuilder private var toolbar: some ToolbarContent {
        ToolbarItem(placement: .primaryAction) {
            switch section {
            case .services:
                Button("Refresh", systemImage: "arrow.clockwise", action: onRefresh)
            case .devices:
                Button("Pair a device", systemImage: "plus", action: onPair)
            default:
                EmptyView()
            }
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
        onRefresh: {}, onPair: {}
    )
    .frame(width: 1000, height: 680)
}
