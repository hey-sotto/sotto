// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import OrchestratorClient
@testable import SottoWorkspace
import Testing

/// The two halves of a project that actually steer a turn: the instructions prepended to
/// it, and the per-project tool overrides resolved against it.
@MainActor
@Suite("Projects settings")
struct ProjectsSettingsTests {
    // MARK: - Instructions

    @Test("saving instructions sends the trimmed draft and nothing else")
    func saveInstructionsSendsTheDraft() async {
        let service = FakeProjectsService()
        service.projects = [makeProject("a", name: "Work")]
        let model = ProjectsModel(service: service)
        await model.load()
        model.instructionsDraft = "  Be concise.  "

        await model.saveInstructions()

        #expect(service.edits.first?.edit.instructions == .set("Be concise."))
        #expect(service.edits.first?.edit.name == nil)
        #expect(model.projects.first?.instructions == "Be concise.")
        #expect(model.instructionsDraft == "Be concise.")
    }

    @Test("saving a blank draft clears the instructions with an explicit null")
    func saveBlankInstructionsClears() async {
        let service = FakeProjectsService()
        service.projects = [makeProject("a", instructions: "Be terse.")]
        let model = ProjectsModel(service: service)
        await model.load()
        model.instructionsDraft = "   "

        await model.saveInstructions()

        #expect(service.edits.first?.edit.instructions == .cleared)
        #expect(model.projects.first?.instructions == nil)
    }

    @Test("a refresh picks up an edit made elsewhere when the draft is untouched")
    func refreshReseedsACleanDraft() async {
        let service = FakeProjectsService()
        service.projects = [makeProject("a", instructions: "Old.")]
        let model = ProjectsModel(service: service)
        await model.load()
        // Another client edited the project between the two loads.
        service.projects = [makeProject("a", instructions: "Remote new text.")]

        await model.load()

        #expect(model.instructionsDraft == "Remote new text.")
        // Otherwise Save lights up on its own and writing it reverts the other edit.
        #expect(model.hasUnsavedInstructions == false)
    }

    @Test("a refresh never overwrites a draft the human is still typing")
    func refreshKeepsADirtyDraft() async {
        let service = FakeProjectsService()
        service.projects = [makeProject("a", instructions: "Old.")]
        let model = ProjectsModel(service: service)
        await model.load()
        model.instructionsDraft = "Half typed thought."
        service.projects = [makeProject("a", instructions: "Remote new text.")]

        await model.load()

        #expect(model.instructionsDraft == "Half typed thought.")
    }

    @Test("switching away and back keeps an unsaved draft instead of discarding it")
    func draftSurvivesAProjectRoundTrip() async {
        let service = FakeProjectsService()
        service.projects = [makeProject("a", createdAt: 20), makeProject("b", createdAt: 10)]
        let model = ProjectsModel(service: service)
        await model.load()
        model.instructionsDraft = "Half typed thought."

        await model.select("b")

        #expect(model.instructionsDraft.isEmpty)

        await model.select("a")

        #expect(model.instructionsDraft == "Half typed thought.")
        #expect(model.hasUnsavedInstructions)
    }

    @Test("a saved draft is not resurrected on the way back")
    func savedDraftIsNotStashed() async {
        let service = FakeProjectsService()
        service.projects = [makeProject("a", createdAt: 20), makeProject("b", createdAt: 10)]
        let model = ProjectsModel(service: service)
        await model.load()
        model.instructionsDraft = "Be concise."
        await model.saveInstructions()

        await model.select("b")
        await model.select("a")

        #expect(model.instructionsDraft == "Be concise.")
        #expect(model.hasUnsavedInstructions == false)
    }

    @Test("a failed save keeps the draft rather than reverting what was typed")
    func failedSaveKeepsTheDraft() async {
        let service = FakeProjectsService()
        service.projects = [makeProject("a", instructions: "Be terse.")]
        service.updateFailure = OrchestratorError.transport("connection refused")
        let model = ProjectsModel(service: service)
        await model.load()
        model.instructionsDraft = "Be terse. Use lists."

        await model.saveInstructions()

        #expect(model.instructionsDraft == "Be terse. Use lists.")
        #expect(model.hasUnsavedInstructions)
        #expect(model.errorMessage?.contains("connection refused") == true)
    }

    @Test("an unchanged draft is not written back")
    func saveUnchangedInstructionsIsANoOp() async {
        let service = FakeProjectsService()
        service.projects = [makeProject("a", instructions: "Be terse.")]
        let model = ProjectsModel(service: service)
        await model.load()

        await model.saveInstructions()

        #expect(service.edits.isEmpty)
        #expect(model.hasUnsavedInstructions == false)
    }

    @Test("an edited draft is reported as unsaved until it is written")
    func unsavedInstructionsAreVisible() async {
        let service = FakeProjectsService()
        service.projects = [makeProject("a", instructions: "Be terse.")]
        let model = ProjectsModel(service: service)
        await model.load()

        model.instructionsDraft = "Be terse. Use lists."

        #expect(model.hasUnsavedInstructions)

        await model.saveInstructions()

        #expect(model.hasUnsavedInstructions == false)
    }

    // MARK: - Tool overrides

    @Test("a tool with no override inherits")
    func overrideStateDefaultsToInherit() async {
        let service = FakeProjectsService()
        service.projects = [makeProject("a", toolOverrides: ["send_sms": true])]
        service.tools = [makeTool("send_sms", executor: "mac"), makeTool("place_call")]
        let model = ProjectsModel(service: service)
        await model.load()

        #expect(model.overrideState(for: "send_sms") == .enabled)
        #expect(model.overrideState(for: "place_call") == .inherit)
    }

    @Test("the Default segment reads the account-wide verdict from the server")
    func defaultStateShowsEffectiveValue() async {
        let service = FakeProjectsService()
        service.projects = [makeProject("a")]
        service.tools = [makeTool("web_search", executor: "mac"), makeTool("send_sms")]
        service.globalPolicy = [
            makePolicyEntry("web_search", executor: "mac", row: true, effective: true),
            makePolicyEntry("send_sms", row: nil, effective: false),
        ]
        let model = ProjectsModel(service: service)
        await model.load()

        #expect(model.label(for: .inherit, tool: "web_search") == "Default (on)")
        #expect(model.label(for: .inherit, tool: "send_sms") == "Default (off)")
        #expect(model.label(for: .disabled, tool: "web_search") == "Off")
    }

    @Test("with no policy read the Default segment says Default and nothing it cannot back")
    func defaultStateWithoutPolicyIsPlain() async {
        let service = FakeProjectsService()
        service.projects = [makeProject("a")]
        service.tools = [makeTool("web_search", executor: "mac")]
        service.globalPolicyFailure = OrchestratorError.transport("no route")
        let model = ProjectsModel(service: service)
        await model.load()

        #expect(model.label(for: .inherit, tool: "web_search") == "Default")
    }

    @Test("a phone tool's stored project true is ignored by the loop, so it reads as Default")
    func phoneToolStoredOnReadsAsDefault() async {
        let service = FakeProjectsService()
        service.projects = [makeProject("a", toolOverrides: ["send_sms": true, "web_search": true])]
        service.tools = [makeTool("send_sms"), makeTool("web_search", executor: "mac")]
        let model = ProjectsModel(service: service)
        await model.load()

        #expect(model.overrideState(for: "send_sms") == .inherit)
        #expect(model.overrideState(for: "web_search") == .enabled)
    }

    @Test("editing another tool drops a stale phone true, which the server would refuse")
    func stalePhoneTrueIsNotResent() async {
        // A phone tool stored as on (from before the rule existed) shows as Default, so the
        // user cannot clear it, and the server 422s a map that still carries it.
        let service = FakeProjectsService()
        service.projects = [makeProject("a", toolOverrides: ["send_sms": true, "place_call": false])]
        service.tools = [
            makeTool("send_sms"), makeTool("place_call"), makeTool("web_search", executor: "mac"),
        ]
        let model = ProjectsModel(service: service)
        await model.load()

        await model.setOverride(tool: "web_search", to: .enabled)

        #expect(service.edits.first?.edit.toolOverrides == ["place_call": false, "web_search": true])
    }

    @Test("choosing Off for a phone tool with a stale true still sends false")
    func offForAPhoneToolStillSendsFalse() async {
        let service = FakeProjectsService()
        service.projects = [makeProject("a", toolOverrides: ["send_sms": true])]
        service.tools = [makeTool("send_sms")]
        let model = ProjectsModel(service: service)
        await model.load()

        await model.setOverride(tool: "send_sms", to: .disabled)

        #expect(service.edits.first?.edit.toolOverrides == ["send_sms": false])
    }

    @Test("a failed global policy read is reported, and Default stays plain")
    func policyReadFailureIsReported() async {
        let service = FakeProjectsService()
        service.projects = [makeProject("a")]
        service.tools = [makeTool("web_search", executor: "mac")]
        service.globalPolicyFailure = OrchestratorError.transport("no route")
        let model = ProjectsModel(service: service)

        await model.load()

        #expect(model.errorMessage == "Could not reach the brain: no route")
        #expect(model.label(for: .inherit, tool: "web_search") == "Default")
    }

    @Test("each tool's segments follow its executor")
    func optionsFollowTheExecutor() async {
        let service = FakeProjectsService()
        service.projects = [makeProject("a")]
        service.tools = [makeTool("send_sms"), makeTool("web_search", executor: "mac")]
        let model = ProjectsModel(service: service)
        await model.load()

        #expect(model.options(for: service.tools[0]) == [.inherit, .disabled])
        #expect(model.options(for: service.tools[1]) == [.inherit, .enabled, .disabled])
    }

    @Test("setting an override sends the whole map, not just the changed key")
    func setOverrideSendsTheWholeMap() async {
        let service = FakeProjectsService()
        service.projects = [makeProject("a", toolOverrides: ["send_sms": true])]
        service.tools = [makeTool("send_sms", executor: "mac"), makeTool("place_call")]
        let model = ProjectsModel(service: service)
        await model.load()

        await model.setOverride(tool: "place_call", to: .disabled)

        #expect(service.edits.first?.edit.toolOverrides == ["send_sms": true, "place_call": false])
        #expect(model.overrideState(for: "place_call") == .disabled)
        #expect(model.overrideState(for: "send_sms") == .enabled)
    }

    @Test("returning a tool to inherit removes its key, which a merge could not express")
    func inheritRemovesTheKey() async {
        let service = FakeProjectsService()
        service.projects = [makeProject("a", toolOverrides: ["send_sms": true, "place_call": false])]
        service.tools = [makeTool("send_sms", executor: "mac"), makeTool("place_call")]
        let model = ProjectsModel(service: service)
        await model.load()

        await model.setOverride(tool: "send_sms", to: .inherit)

        #expect(service.edits.first?.edit.toolOverrides == ["place_call": false])
        #expect(model.overrideState(for: "send_sms") == .inherit)
    }

    @Test("setting an override with nothing open does not reach the server")
    func setOverrideNeedsAnOpenProject() async {
        let service = FakeProjectsService()
        service.tools = [makeTool("send_sms", executor: "mac")]
        let model = ProjectsModel(service: service)
        await model.load()

        await model.setOverride(tool: "send_sms", to: .enabled)

        #expect(service.edits.isEmpty)
    }

    @Test("a failed override write leaves the stored state alone and reports why")
    func setOverrideFailureIsReported() async {
        let service = FakeProjectsService()
        service.projects = [makeProject("a", toolOverrides: ["send_sms": true])]
        service.tools = [makeTool("send_sms", executor: "mac")]
        service.updateFailure = OrchestratorError.api(
            status: 404,
            message: "unknown project: a",
            type: "not_found",
            param: "project_id",
            code: "not_found"
        )
        let model = ProjectsModel(service: service)
        await model.load()

        await model.setOverride(tool: "send_sms", to: .disabled)

        #expect(model.overrideState(for: "send_sms") == .enabled)
        #expect(model.errorMessage == "unknown project: a")
    }
}
