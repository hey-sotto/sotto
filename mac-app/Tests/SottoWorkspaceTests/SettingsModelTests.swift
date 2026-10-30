// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import Foundation
import OrchestratorClient
@testable import SottoWorkspace
import Supervisor
import Testing

@MainActor
@Suite("Settings model")
struct SettingsModelTests {
    // MARK: - Loading and editing

    @Test("the surface opens on what was persisted")
    func loadsPersistedSettings() {
        let store = FakeSettingsStore(settings: SottoSettings(orchestratorPort: 8123))
        let model = SettingsModel(store: store, applier: FakeSettingsApplier())

        #expect(model.draft.orchestratorPort == 8123)
        #expect(!model.isDirty)
        #expect(model.phase == .idle)
    }

    @Test("an edit is dirty until it is saved, and reverting drops it")
    func editingMakesTheDraftDirty() {
        let model = SettingsModel(store: FakeSettingsStore(), applier: FakeSettingsApplier())

        model.draft.orchestratorPort = 8123
        #expect(model.isDirty)

        model.revert()
        #expect(model.draft.orchestratorPort == 8000)
        #expect(!model.isDirty)
    }

    @Test("whitespace a text field collected does not count as an edit")
    func trailingWhitespaceIsNotAnEdit() {
        let model = SettingsModel(store: FakeSettingsStore(), applier: FakeSettingsApplier())

        model.draft.relayURL = "   "

        // The saved value is empty and this trims to empty, so nothing has changed.
        #expect(!model.isDirty)
    }

    // MARK: - Saving

    @Test("saving persists the trimmed settings and hands the fleet its new configuration")
    func savePersistsAndApplies() async {
        let store = FakeSettingsStore()
        let applier = FakeSettingsApplier()
        let model = SettingsModel(store: store, applier: applier)

        model.draft.orchestratorPort = 8123
        model.draft.relayURL = " https://relay.example.com "
        await model.save()

        #expect(store.saved?.orchestratorPort == 8123)
        #expect(store.saved?.relayURL == "https://relay.example.com")
        #expect(applier.configurations.last?.orchestratorPort == 8123)
        #expect(applier.configurations.last?.relayURL == "https://relay.example.com")
        #expect(model.draft.relayURL == "https://relay.example.com")
        #expect(!model.isDirty)
        #expect(model.phase == .saved)
        #expect(model.errorMessage == nil)
    }

    @Test("invalid settings are refused before anything is written")
    func saveRefusesInvalidSettings() async {
        let store = FakeSettingsStore()
        let applier = FakeSettingsApplier()
        let model = SettingsModel(store: store, applier: applier)

        model.draft.orchestratorPort = 42
        await model.save()

        // A port the app cannot bind must not reach the fleet: the service would fail
        // to start minutes later with the reason buried in a log.
        #expect(store.saved == nil)
        #expect(applier.configurations.isEmpty)
        #expect(model.errorMessage != nil)
        #expect(model.issues.map(\.field) == [.orchestratorPort])
        #expect(model.phase == .idle)
    }

    @Test("a save that changes nothing the services read does not reconfigure them")
    func saveWithNoServiceChangeSkipsTheFleet() async {
        let applier = FakeSettingsApplier()
        let model = SettingsModel(store: FakeSettingsStore(), applier: applier)

        model.setStartAtLogin(true)
        await model.save()

        #expect(applier.loginItemCalls == [true])
        #expect(applier.configurations.isEmpty)
    }

    @Test("turning the login item on registers it, and a failure is surfaced")
    func loginItemFailureIsSurfaced() async {
        let store = FakeSettingsStore()
        let applier = FakeSettingsApplier()
        applier.loginItemFailure = FakeSettingsError.denied
        let model = SettingsModel(store: store, applier: applier)

        model.setStartAtLogin(true)
        await model.save()

        // The rest of the settings still saved: only the login item failed, and saying
        // so is better than rolling back a port change the operator asked for.
        #expect(store.saved?.startAtLogin == true)
        #expect(model.errorMessage != nil)
    }

    @Test("the two launch toggles stay consistent through the model")
    func launchTogglesStayLinked() {
        let model = SettingsModel(store: FakeSettingsStore(), applier: FakeSettingsApplier())

        model.setOpenWindowAtLaunch(true)
        #expect(model.draft.startAtLogin)

        model.setStartAtLogin(false)
        #expect(!model.draft.openWindowAtLaunch)
    }

    @Test("saving just the launch preferences leaves the rest of the draft pending")
    func saveLaunchPreferencesIsNarrow() async {
        let store = FakeSettingsStore()
        let applier = FakeSettingsApplier()
        let model = SettingsModel(store: store, applier: applier)

        model.draft.orchestratorPort = 8123
        model.setStartAtLogin(true)
        await model.saveLaunchPreferences()

        // The first-run walkthrough sets these two toggles, and it must not commit a
        // port somebody was still typing into Settings in another window.
        #expect(store.saved?.startAtLogin == true)
        #expect(store.saved?.orchestratorPort == 8000)
        #expect(applier.loginItemCalls == [true])
        #expect(applier.configurations.isEmpty)
        #expect(model.draft.orchestratorPort == 8123)
        #expect(model.isDirty)
    }

    // MARK: - Tools

    @Test("the tools group lists the registry and reads each toggle from the server policy")
    func settingsTogglesReadServerPolicy() async {
        let tools = FakeToolPolicyService()
        tools.catalog = [makeToolEntry("send_sms"), makeToolEntry("get_battery", risk: .low)]
        tools.policy = [
            makePolicyEntry("send_sms", row: true, effective: true),
            makePolicyEntry("get_battery", row: nil, effective: false),
        ]
        let model = SettingsModel(store: FakeSettingsStore(), applier: FakeSettingsApplier(), tools: tools)

        await model.loadTools()

        #expect(model.tools.map(\.name) == ["send_sms", "get_battery"])
        #expect(model.isToolEnabled("send_sms"))
        // Tools are off by default (tools.md section 4.1), so a tool with no row and no
        // inherited verdict is off.
        #expect(!model.isToolEnabled("get_battery"))
        #expect(model.errorMessage == nil)
    }

    @Test("a toggle the phone flipped shows up on the next read, with no local echo to disagree")
    func toggleReflectsAnEditMadeElsewhere() async {
        let tools = FakeToolPolicyService()
        tools.catalog = [makeToolEntry("send_sms")]
        tools.policy = [makePolicyEntry("send_sms", row: false, effective: false)]
        let model = SettingsModel(store: FakeSettingsStore(), applier: FakeSettingsApplier(), tools: tools)
        await model.loadTools()
        #expect(!model.isToolEnabled("send_sms"))

        tools.policy = [makePolicyEntry("send_sms", row: true, effective: true)]
        await model.loadTools()

        #expect(model.isToolEnabled("send_sms"))
    }

    @Test("a toggle is written through, then shown from a re-read of the policy")
    func toolToggleWritesThroughThenRereads() async {
        let tools = FakeToolPolicyService()
        tools.catalog = [makeToolEntry("send_sms")]
        tools.policy = [makePolicyEntry("send_sms", row: nil, effective: false)]
        let model = SettingsModel(store: FakeSettingsStore(), applier: FakeSettingsApplier(), tools: tools)
        await model.loadTools()

        await model.setTool("send_sms", enabled: true)

        #expect(tools.writes.count == 1)
        #expect(tools.writes.first?.tool == "send_sms")
        #expect(tools.writes.first?.enabled == true)
        #expect(model.isToolEnabled("send_sms"))
    }

    @Test("a write-through that fails leaves the toggle where it was")
    func toolToggleRollsBackOnFailure() async {
        let tools = FakeToolPolicyService()
        tools.catalog = [makeToolEntry("send_sms")]
        tools.policy = [makePolicyEntry("send_sms", row: false, effective: false)]
        tools.writeFailure = OrchestratorError.transport("no route to the brain")
        let model = SettingsModel(store: FakeSettingsStore(), applier: FakeSettingsApplier(), tools: tools)
        await model.loadTools()

        await model.setTool("send_sms", enabled: true)

        // The Mac is the source of truth for enablement; showing a tool as enabled that
        // the store never accepted would promise the phone a capability it does not have.
        #expect(!model.isToolEnabled("send_sms"))
        #expect(model.errorMessage == "Could not reach the brain: no route to the brain")
    }

    @Test("a policy read that fails is reported and shows every tool off rather than a stale echo")
    func policyReadFailureIsReported() async {
        let tools = FakeToolPolicyService()
        tools.catalog = [makeToolEntry("send_sms")]
        tools.policyFailure = OrchestratorError.transport("no route to the brain")
        let model = SettingsModel(store: FakeSettingsStore(), applier: FakeSettingsApplier(), tools: tools)

        await model.loadTools()

        #expect(model.tools.map(\.name) == ["send_sms"])
        #expect(!model.isToolEnabled("send_sms"))
        #expect(model.errorMessage == "Could not reach the brain: no route to the brain")
    }

    @Test("with no orchestrator seam the tools group is simply absent")
    func toolsAreOptional() async {
        let model = SettingsModel(store: FakeSettingsStore(), applier: FakeSettingsApplier())

        await model.loadTools()
        await model.setTool("send_sms", enabled: true)

        #expect(model.tools.isEmpty)
        #expect(!model.isToolEnabled("send_sms"))
    }
}
