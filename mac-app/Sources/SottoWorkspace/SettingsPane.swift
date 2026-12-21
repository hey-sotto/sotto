// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

import OrchestratorClient
import SottoDesign
import Supervisor
import SwiftUI

/// The Settings section of the workspace: everything about how this Mac runs the
/// appliance, in one scrolling column.
///
/// Seven groups, in the order they matter to somebody who just installed this: how sotto
/// starts, where the services listen, which model answers, which tools the phone may
/// run, how the link falls back, and how a newer sotto arrives. Ports, models, and the relay are saved together
/// (they only reach a service when it next starts); a tool toggle is written through on
/// the spot, because the canonical store is what the dispatcher reads.
public struct SettingsPane: View {
    @ObservedObject var model: SettingsModel
    let updates: UpdatesModel?
    let onRunSetupAgain: (() -> Void)?

    /// Creates the pane.
    ///
    /// - Parameters:
    ///   - model: The settings model.
    ///   - updates: The updates model, or nil to leave the group out (a preview).
    ///   - onRunSetupAgain: Reopens the first-run walkthrough, or nil to leave the
    ///     button out (a preview, or a host with no onboarding).
    public init(
        model: SettingsModel,
        updates: UpdatesModel? = nil,
        onRunSetupAgain: (() -> Void)? = nil
    ) {
        self.model = model
        self.updates = updates
        self.onRunSetupAgain = onRunSetupAgain
    }

    public var body: some View {
        VStack(spacing: 0) {
            ScrollView {
                VStack(alignment: .leading, spacing: 26) {
                    launchGroup
                    portsGroup
                    modelEngineGroup
                    toolsGroup
                    relayGroup
                    updatesGroup
                    licensesGroup
                }
                .padding(24)
                .frame(maxWidth: 640, alignment: .leading)
                .frame(maxWidth: .infinity, alignment: .leading)
            }
            footer
        }
        .background(SottoColor.surface0)
        .task {
            // Detect first so the tool note below reads the saved URL.
            await model.detectSearxng()
            announceSearxng()
            await model.loadTools()
        }
        .onChange(of: model.visibleSearxngNotice) { _, _ in
            announceSearxng()
        }
    }

    /// Speaks the "found it" note once, however many times it appears or panes ask.
    private func announceSearxng() {
        if let notice = model.takeSearxngAnnouncement() {
            AccessibilityNotification.Announcement(notice).post()
        }
    }

    // MARK: - Groups

    private var launchGroup: some View {
        group("Startup", "When sotto is running and whether it opens a window.") {
            toggleRow(
                "Start sotto when I log in",
                help: "The brain only answers while it is running.",
                isOn: model.draft.startAtLogin,
                set: model.setStartAtLogin
            )
            toggleRow(
                "Open the main window at launch",
                help: "Off keeps sotto in the menu bar until you open it.",
                isOn: model.draft.openWindowAtLaunch,
                set: model.setOpenWindowAtLaunch
            )
            if let onRunSetupAgain {
                Button("Run first-run setup again", action: onRunSetupAgain)
                    .buttonStyle(.plain)
                    .font(SottoFont.body(size: 12))
                    .foregroundStyle(SottoColor.amber)
                    .padding(.top, 2)
            }
        }
    }

    private var portsGroup: some View {
        group(
            "Ports",
            "Where the local services listen. Loopback only: nothing here is reachable from the network."
        ) {
            portRow("Orchestrator", field: .orchestratorPort, value: $model.draft.orchestratorPort)
            portRow("Model engine (Ollama)", field: .ollamaPort, value: $model.draft.ollamaPort)
        }
    }

    private var modelEngineGroup: some View {
        group(
            "Model engine",
            "How the brain reaches Ollama. It talks to Ollama directly unless you turn the proxy on."
        ) {
            toggleRow(
                "Let sotto run the model engine",
                help: "sotto owns the Ollama agent (its version and settings), instead of using "
                    + "one already running. Turn off any other Ollama first, or leave this off to "
                    + "use the running one.",
                isOn: model.draft.manageModelEngine,
                set: model.setManageModelEngine
            )
            ProxyFields(
                isOn: model.draft.routeThroughProxy,
                setOn: model.setRouteThroughProxy,
                url: $model.draft.ollamaHostOverride,
                apiKey: $model.draft.ollamaApiKey,
                urlIssue: model.draft.routeThroughProxy
                    ? model.draft.issue(for: .ollamaHostOverride)?.message : nil
            )
        }
    }

    private var toolsGroup: some View {
        group("Tools", "What the phone may do on your behalf. Every tool is off until you turn it on.") {
            toggleRow(
                "Let the brain call tools",
                help: "Off means the brain can name tools but never call one, whatever the switches below say. "
                    + "Applies the next time the orchestrator starts.",
                isOn: model.draft.toolsEnabled,
                set: model.setToolsEnabled
            )
            textRow(
                "Web search (SearXNG URL)",
                field: .searxngURL,
                placeholder: "no web search",
                help: "Web search needs a SearXNG on this Mac. "
                    + "Setup steps: github.com/hey-sotto/sotto/tree/main/deploy/searxng",
                value: $model.draft.searxngURL
            )
            if let found = model.visibleSearxngNotice {
                Text(found)
                    .font(SottoFont.body(size: 11))
                    .foregroundStyle(SottoColor.slate)
            }
            if let notice = model.toolsNotice {
                Text(notice)
                    .font(SottoFont.body(size: 12))
                    .foregroundStyle(SottoColor.peach)
            } else if model.tools.isEmpty {
                Text("The tool list comes from the brain. Start the orchestrator to see it.")
                    .font(SottoFont.body(size: 12))
                    .foregroundStyle(SottoColor.slate)
            } else {
                ForEach(model.tools) { tool in
                    toolRow(tool)
                }
            }
        }
    }

    @ViewBuilder private var updatesGroup: some View {
        if let updates {
            group("Updates", "How this Mac gets a newer sotto. Nothing installs itself.") {
                UpdatesSection(model: updates)
            }
        }
    }

    private var licensesGroup: some View {
        group("Licenses", "Open source components that Mac transcription uses, and their notices.") {
            LicensesSection()
        }
    }

    private var relayGroup: some View {
        group(
            "Relay",
            "Used only when your phone and this Mac cannot reach each other directly. "
                + "Relays forward encrypted bytes and can read nothing."
        ) {
            textRow(
                "Relay URL",
                field: .relayURL,
                placeholder: "default relays",
                value: $model.draft.relayURL
            )
            portRow(
                "Transport port",
                field: .irohBindPort,
                value: $model.draft.irohBindPort,
                help: "0 picks any free port."
            )
        }
    }

    // MARK: - Footer

    private var footer: some View {
        VStack(spacing: 0) {
            Divider().overlay(SottoColor.slateDim.opacity(0.4))
            HStack(spacing: 10) {
                statusText
                Spacer()
                Button("Revert", action: model.revert)
                    .buttonStyle(.plain)
                    .font(SottoFont.body(size: 12))
                    .foregroundStyle(SottoColor.slate)
                    .disabled(!model.isDirty)
                Button("Save") {
                    Task { await model.save() }
                }
                .buttonStyle(.borderedProminent)
                .tint(SottoColor.amber)
                // Enabled only on a real, valid change: these fields move where services
                // listen, so an always-live Save invites writing a half-typed port.
                .disabled(!model.isDirty || !model.issues.isEmpty || model.phase == .saving)
            }
            .padding(.horizontal, 24)
            .padding(.vertical, 12)
        }
        .background(SottoColor.surface1)
    }

    @ViewBuilder private var statusText: some View {
        if let message = model.errorMessage {
            Text(message)
                .font(SottoFont.body(size: 11))
                .foregroundStyle(SottoColor.peach)
                .lineLimit(2)
        } else if model.isDirty {
            Text(
                "Ports, models, and the relay apply the next time each service starts. "
                    + "This window follows a port change at the next launch of sotto."
            )
            .font(SottoFont.body(size: 11))
            .foregroundStyle(SottoColor.slate)
        } else if model.phase == .saved {
            Text("Saved.")
                .font(SottoFont.body(size: 11))
                .foregroundStyle(SottoColor.teal)
        }
    }
}

#Preview {
    SettingsPane(
        model: SettingsModel(store: UserDefaultsSettingsStore(), applier: PreviewSettingsApplier())
    )
    .frame(width: 720, height: 620)
    .preferredColorScheme(.dark)
}

/// A do-nothing applier, so the pane previews without a supervisor.
private struct PreviewSettingsApplier: SettingsApplier {
    func apply(_: ServiceConfiguration) async {}
    func setLoginItem(enabled _: Bool) async throws {}
}
