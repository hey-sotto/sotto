// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import Supervisor
import SwiftUI

/// One service as the panel needs to render it: a stable identity, a name, a state, and
/// what it is currently costing.
public struct PanelService: Identifiable, Equatable {
    public let id: String
    public let name: String
    public let state: ServiceState
    /// The live process readings, or nil where none have been taken (a preview, or a
    /// surface with no supervisor behind it).
    public let telemetry: ServiceTelemetry?

    /// Creates a panel row model.
    ///
    /// - Parameters:
    ///   - id: A stable identity (the service's raw value).
    ///   - name: The display name.
    ///   - state: The lifecycle state.
    ///   - telemetry: The live process readings. Defaults to none.
    public init(id: String, name: String, state: ServiceState, telemetry: ServiceTelemetry? = nil) {
        self.id = id
        self.name = name
        self.state = state
        self.telemetry = telemetry
    }
}

/// The branded menu-bar panel: the SOTTO wordmark, a live master waveform tied to fleet
/// health, one channel strip per service, and compact footer actions.
///
/// The panel is presentation only. Every action is an injected closure the executable
/// wires to `SupervisorModel`, and the services arrive as `PanelService` values, so this
/// renders in a preview with no supervisor.
public struct PanelView: View {
    private let health: SupervisorHealth
    private let services: [PanelService]
    private let onOpenWorkspace: () -> Void
    private let onStart: (String) -> Void
    private let onStop: (String) -> Void
    private let onRestart: (String) -> Void
    private let onStartAll: () -> Void
    private let onRefresh: () -> Void
    private let onPair: () -> Void
    private let onQuit: () -> Void

    /// Creates the panel. See the property docs for each closure's role.
    public init(
        health: SupervisorHealth,
        services: [PanelService],
        onOpenWorkspace: @escaping () -> Void,
        onStart: @escaping (String) -> Void,
        onStop: @escaping (String) -> Void,
        onRestart: @escaping (String) -> Void,
        onStartAll: @escaping () -> Void,
        onRefresh: @escaping () -> Void,
        onPair: @escaping () -> Void,
        onQuit: @escaping () -> Void
    ) {
        self.health = health
        self.services = services
        self.onOpenWorkspace = onOpenWorkspace
        self.onStart = onStart
        self.onStop = onStop
        self.onRestart = onRestart
        self.onStartAll = onStartAll
        self.onRefresh = onRefresh
        self.onPair = onPair
        self.onQuit = onQuit
    }

    public var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            header
            waveform
            Divider().overlay(SottoColor.slateDim.opacity(0.4))
            if !services.isEmpty {
                strips
            }
            Divider().overlay(SottoColor.slateDim.opacity(0.4))
            footer
        }
        .padding(12)
        .frame(width: 300)
        .background(SottoColor.surface0)
        // The panel is always branded dark so its system-drawn chrome (scrollbars,
        // materials, focus rings) matches the deep-teal canvas rather than following
        // the system appearance.
        .preferredColorScheme(.dark)
    }

    private var header: some View {
        let presentation = HealthPresentation(for: health)
        return HStack {
            Text("SOTTO")
                .font(SottoFont.wordmark(size: 15))
                .tracking(1.5)
                .foregroundStyle(SottoColor.mint)
            Spacer()
            Text(presentation.title)
                .font(SottoFont.heading(size: 13))
                .foregroundStyle(presentation.accent)
        }
        .padding(.bottom, 8)
    }

    private var waveform: some View {
        WaveformGlyph(health: health)
            .frame(height: 34)
            .padding(.bottom, 10)
            .accessibilityHidden(true)
    }

    private var strips: some View {
        VStack(spacing: 2) {
            ForEach(services) { service in
                ChannelStrip(
                    name: service.name,
                    state: service.state,
                    onStart: { onStart(service.id) },
                    onStop: { onStop(service.id) },
                    onRestart: { onRestart(service.id) }
                )
            }
        }
        .padding(.vertical, 6)
    }

    private var footer: some View {
        HStack(spacing: 12) {
            Button("Open Sotto", action: onOpenWorkspace)
                .foregroundStyle(SottoColor.mint)
            Button("Pair a device", action: onPair)
                .foregroundStyle(SottoColor.amber)
            Spacer()
            Button("Start all", action: onStartAll)
            Button("Refresh", action: onRefresh)
            Button("Quit", action: onQuit)
                .keyboardShortcut("q")
        }
        .buttonStyle(.plain)
        .font(SottoFont.body(size: 12))
        .foregroundStyle(SottoColor.slate)
        .padding(.top, 8)
    }
}

#Preview("Healthy") {
    PanelView(
        health: .healthy,
        services: [
            PanelService(id: "ollama", name: "Model engine (Ollama)", state: .running),
            PanelService(id: "parakeet", name: "Speech to text (Parakeet)", state: .running),
            PanelService(id: "kokoro", name: "Text to speech (Kokoro)", state: .starting),
            PanelService(id: "orchestrator", name: "Orchestrator", state: .running),
            PanelService(id: "sidecar", name: "Transport (sidecar)", state: .stopped),
        ],
        onOpenWorkspace: {},
        onStart: { _ in }, onStop: { _ in }, onRestart: { _ in },
        onStartAll: {}, onRefresh: {}, onPair: {}, onQuit: {}
    )
}
