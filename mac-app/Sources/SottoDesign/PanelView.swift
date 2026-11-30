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
    /// Whether this service is an adopted external instance (running, but managed
    /// outside Sotto), so it reports no telemetry and the UI can say where it came
    /// from rather than leaving the blank readings unexplained (issue #380).
    public let isExternal: Bool
    /// How the model engine compares with the version Sotto is tested with. Only the
    /// Ollama row carries one; every other service leaves it nil.
    public let engine: EngineStatus?

    /// Creates a panel row model.
    ///
    /// - Parameters:
    ///   - id: A stable identity (the service's raw value).
    ///   - name: The display name.
    ///   - state: The lifecycle state.
    ///   - telemetry: The live process readings. Defaults to none.
    ///   - isExternal: Whether the service is an adopted external instance. Defaults to false.
    ///   - engine: The engine version comparison (Ollama only). Defaults to none.
    public init(
        id: String,
        name: String,
        state: ServiceState,
        telemetry: ServiceTelemetry? = nil,
        isExternal: Bool = false,
        engine: EngineStatus? = nil
    ) {
        self.id = id
        self.name = name
        self.state = state
        self.telemetry = telemetry
        self.isExternal = isExternal
        self.engine = engine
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
    private let isLocked: Bool
    private let isBusy: Bool
    private let lockError: String?
    private let onOpenWorkspace: () -> Void
    private let onStart: (String) -> Void
    private let onStop: (String) -> Void
    private let onRestart: (String) -> Void
    private let onStartAll: () -> Void
    private let onRefresh: () -> Void
    private let onPair: () -> Void
    private let onLock: () -> Void
    private let onUnlock: (String?) -> Void
    private let onQuit: () -> Void

    /// The key/passphrase typed into the re-unlock field, kept local to the panel so it
    /// never leaves this view and is cleared as soon as it is handed to the controller.
    @State private var unlockKey: String = ""

    /// Creates the panel. See the property docs for each closure's role.
    ///
    /// The lock parameters default to an unlocked, idle store so existing call sites and
    /// previews that do not drive the panic lock keep compiling.
    public init(
        health: SupervisorHealth,
        services: [PanelService],
        isLocked: Bool = false,
        isBusy: Bool = false,
        lockError: String? = nil,
        onOpenWorkspace: @escaping () -> Void,
        onStart: @escaping (String) -> Void,
        onStop: @escaping (String) -> Void,
        onRestart: @escaping (String) -> Void,
        onStartAll: @escaping () -> Void,
        onRefresh: @escaping () -> Void,
        onPair: @escaping () -> Void,
        onLock: @escaping () -> Void = {},
        onUnlock: @escaping (String?) -> Void = { _ in },
        onQuit: @escaping () -> Void
    ) {
        self.health = health
        self.services = services
        self.isLocked = isLocked
        self.isBusy = isBusy
        self.lockError = lockError
        self.onOpenWorkspace = onOpenWorkspace
        self.onStart = onStart
        self.onStop = onStop
        self.onRestart = onRestart
        self.onStartAll = onStartAll
        self.onRefresh = onRefresh
        self.onPair = onPair
        self.onLock = onLock
        self.onUnlock = onUnlock
        self.onQuit = onQuit
    }

    public var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            header
            waveform
            if isLocked {
                lockBanner
            }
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
            if isLocked {
                Label("Locked", systemImage: "lock.fill")
                    .labelStyle(.titleAndIcon)
                    .font(SottoFont.heading(size: 13))
                    .foregroundStyle(SottoColor.peach)
            } else {
                Text(presentation.title)
                    .font(SottoFont.heading(size: 13))
                    .foregroundStyle(presentation.accent)
            }
        }
        .padding(.bottom, 8)
    }

    private var waveform: some View {
        WaveformGlyph(health: health)
            .frame(height: 34)
            .padding(.bottom, 10)
            .accessibilityHidden(true)
    }

    /// The locked-state banner: an explanation and the re-unlock affordance. Unlocking
    /// requires the phone's session key (or the volume passphrase when the store lives on
    /// a separately encrypted volume); the field is submitted straight to the controller
    /// and cleared, so the key is never held in the view beyond the moment it is used.
    private var lockBanner: some View {
        VStack(alignment: .leading, spacing: 8) {
            Text("The store is locked. The in-memory key was dropped, so no turn is served until you unlock.")
                .font(SottoFont.body(size: 12))
                .foregroundStyle(SottoColor.mint)
                .fixedSize(horizontal: false, vertical: true)
            HStack(spacing: 8) {
                SecureField("Session key", text: $unlockKey)
                    .textFieldStyle(.roundedBorder)
                    .font(SottoFont.body(size: 12))
                    .onSubmit(submitUnlock)
                Button("Unlock", action: submitUnlock)
                    .buttonStyle(.borderedProminent)
                    .tint(SottoColor.amber)
                    .disabled(isBusy)
            }
            if let lockError {
                Text(lockError)
                    .font(SottoFont.body(size: 11))
                    .foregroundStyle(SottoColor.peach)
                    .fixedSize(horizontal: false, vertical: true)
            }
        }
        .padding(10)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(SottoColor.surface1)
        .overlay(
            RoundedRectangle(cornerRadius: 8)
                .stroke(SottoColor.peach.opacity(0.6), lineWidth: 1)
        )
        .clipShape(RoundedRectangle(cornerRadius: 8))
        .padding(.bottom, 10)
    }

    /// Hands the typed key (empty means "no key", for the encryption-off case) to the
    /// controller and clears the field.
    private func submitUnlock() {
        let trimmed = unlockKey.trimmingCharacters(in: .whitespacesAndNewlines)
        onUnlock(trimmed.isEmpty ? nil : trimmed)
        unlockKey = ""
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
            if !isLocked {
                Button("Lock now", action: onLock)
                    .foregroundStyle(SottoColor.peach)
                    .disabled(isBusy)
            }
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

#Preview("Locked") {
    PanelView(
        health: .degraded,
        services: [
            PanelService(id: "orchestrator", name: "Orchestrator", state: .stopped),
            PanelService(id: "sidecar", name: "Transport (sidecar)", state: .stopped),
        ],
        isLocked: true,
        onOpenWorkspace: {},
        onStart: { _ in }, onStop: { _ in }, onRestart: { _ in },
        onStartAll: {}, onRefresh: {}, onPair: {},
        onLock: {}, onUnlock: { _ in }, onQuit: {}
    )
}
