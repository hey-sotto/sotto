// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import OrchestratorClient
@testable import SottoWorkspace
import Testing

/// The two honest notices the tool surfaces owe the owner: a switch that is on but not
/// in effect says why, and a brain too old to report policy says to update it.
@MainActor
@Suite("Tool policy notices")
struct ToolPolicyNoticeTests {
    private let oldBrain = OrchestratorError.api(
        status: 404,
        message: "Not Found",
        type: nil,
        param: nil,
        code: nil
    )

    @Test("a web search switch that is on but withheld says it needs a SearXNG URL")
    func withheldWebSearchNamesTheMissingURL() async {
        let tools = FakeToolPolicyService()
        tools.catalog = [makeToolEntry("web_search", risk: .low), makeToolEntry("get_battery", risk: .low)]
        tools.policy = [
            makePolicyEntry("web_search", row: true, effective: false),
            makePolicyEntry("get_battery", row: true, effective: true),
        ]
        let model = SettingsModel(store: FakeSettingsStore(), applier: FakeSettingsApplier(), tools: tools)

        await model.loadTools()

        #expect(model.isToolEnabled("web_search"))
        #expect(model.toolNote("web_search") == "needs a SearXNG URL")
        #expect(model.toolNote("get_battery") == nil)
    }

    @Test("a web search switch that is in effect carries no note")
    func effectiveWebSearchHasNoNote() async {
        let tools = FakeToolPolicyService()
        tools.catalog = [makeToolEntry("web_search", risk: .low)]
        tools.policy = [makePolicyEntry("web_search", row: true, effective: true)]
        let model = SettingsModel(store: FakeSettingsStore(), applier: FakeSettingsApplier(), tools: tools)

        await model.loadTools()

        #expect(model.toolNote("web_search") == nil)
    }

    @Test("Settings tells the owner the brain is older when it has no policy route")
    func settingsExplainsAnOlderBrain() async {
        let tools = FakeToolPolicyService()
        tools.catalog = [makeToolEntry("send_sms")]
        tools.policyFailure = oldBrain
        let model = SettingsModel(store: FakeSettingsStore(), applier: FakeSettingsApplier(), tools: tools)

        await model.loadTools()

        #expect(model.toolsNotice == olderBrainMessage)
        #expect(model.errorMessage == nil)
    }

    @Test("a policy read that works clears the older-brain notice")
    func olderBrainNoticeClears() async {
        let tools = FakeToolPolicyService()
        tools.catalog = [makeToolEntry("send_sms")]
        tools.policyFailure = oldBrain
        let model = SettingsModel(store: FakeSettingsStore(), applier: FakeSettingsApplier(), tools: tools)
        await model.loadTools()

        tools.policyFailure = nil
        tools.policy = [makePolicyEntry("send_sms", row: true, effective: true)]
        await model.loadTools()

        #expect(model.toolsNotice == nil)
        #expect(model.isToolEnabled("send_sms"))
    }

    @Test("Settings drops a stale error when the older-brain notice takes over")
    func olderBrainNoticeClearsAStaleError() async {
        let tools = FakeToolPolicyService()
        tools.catalog = [makeToolEntry("send_sms")]
        tools.policy = [makePolicyEntry("send_sms", row: false, effective: false)]
        tools.writeFailure = OrchestratorError.transport("no route")
        let model = SettingsModel(store: FakeSettingsStore(), applier: FakeSettingsApplier(), tools: tools)
        await model.loadTools()
        await model.setTool("send_sms", enabled: true)
        #expect(model.errorMessage != nil)

        tools.writeFailure = nil
        tools.policyFailure = oldBrain
        await model.loadTools()

        #expect(model.toolsNotice == olderBrainMessage)
        #expect(model.errorMessage == nil)
    }

    @Test("Projects keeps the older-brain explanation on screen as a notice, not a banner")
    func projectsExplainsAnOlderBrain() async {
        let service = FakeProjectsService()
        service.projects = [makeProject("a")]
        service.tools = [makeTool("web_search", executor: "mac")]
        service.globalPolicyFailure = oldBrain
        let model = ProjectsModel(service: service)

        await model.load()
        await model.setOverride(tool: "web_search", to: .enabled)

        #expect(model.toolsNotice == olderBrainMessage)
        #expect(model.errorMessage == nil)
        #expect(model.label(for: .inherit, tool: "web_search") == "Default")
    }

    @Test("the Projects notice clears once the policy read works again")
    func projectsNoticeClears() async {
        let service = FakeProjectsService()
        service.projects = [makeProject("a")]
        service.tools = [makeTool("web_search", executor: "mac")]
        service.globalPolicyFailure = oldBrain
        let model = ProjectsModel(service: service)
        await model.load()

        service.globalPolicyFailure = nil
        await model.load()

        #expect(model.toolsNotice == nil)
    }

    @Test("an override edit is refused, not sent as a partial map, when the catalog is unread")
    func overrideEditNeedsTheCatalog() async {
        let service = FakeProjectsService()
        service.projects = [makeProject("a", toolOverrides: ["ghost_tool": true, "place_call": false])]
        service.toolsFailure = OrchestratorError.transport("no route")
        let model = ProjectsModel(service: service)
        await model.load()

        await model.setOverride(tool: "web_search", to: .enabled)

        #expect(service.edits.isEmpty)
        #expect(model.errorMessage != nil)
    }
}
