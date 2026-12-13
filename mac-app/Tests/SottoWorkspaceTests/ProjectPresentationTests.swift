// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

import OrchestratorClient
import SottoDesign
@testable import SottoWorkspace
import Testing

@Suite("Projects presentation")
struct ProjectPresentationTests {
    @Test("a project with nothing set says so rather than rendering a blank line")
    func summaryOfAnEmptyProject() {
        #expect(ProjectListRow.summary(makeProject("a")) == "No instructions or overrides")
    }

    @Test("whitespace-only instructions do not count as instructions")
    func summaryIgnoresBlankInstructions() {
        let project = makeProject("a", instructions: "   \n ")

        #expect(ProjectListRow.summary(project) == "No instructions or overrides")
    }

    @Test("the summary names what the project actually changes")
    func summaryNamesInstructionsAndOverrides() {
        #expect(ProjectListRow.summary(makeProject("a", instructions: "Be terse.")) == "Instructions")
        #expect(ProjectListRow.summary(makeProject("b", toolOverrides: ["send_sms": true])) == "1 tool override")
        #expect(
            ProjectListRow.summary(
                makeProject("c", instructions: "Be terse.", toolOverrides: ["a": true, "b": false])
            ) == "Instructions, 2 tool overrides"
        )
    }

    @Test("the risk dot follows the design's three tiers")
    func riskTints() {
        #expect(ToolOverrideRow.riskTint(.low) == SottoColor.teal)
        #expect(ToolOverrideRow.riskTint(.medium) == SottoColor.amber)
        #expect(ToolOverrideRow.riskTint(.high) == SottoColor.peach)
    }

    @Test("an unrecognized tier renders as the most cautious thing the app can say")
    func unknownRiskIsNotTreatedAsHarmless() {
        #expect(ToolOverrideRow.riskTint(.unknown) == ToolOverrideRow.riskTint(.high))
        #expect(ToolOverrideRow.riskLabel(.unknown) == "Unrecognized")
    }

    @Test("the no-override segment is Default, and says what Default currently resolves to")
    func inheritLabelNamesTheDefault() {
        // The loop layers tool_policy narrowest-first (tools.md 4.2), so an absent project
        // override inherits the account-wide verdict. The segment reads that verdict off
        // GET /v1/tools/policy instead of guessing.
        #expect(ToolOverrideState.inherit.label == "Default")
        #expect(ToolOverrideState.inherit.label(defaultEffective: true) == "Default (on)")
        #expect(ToolOverrideState.inherit.label(defaultEffective: false) == "Default (off)")
        #expect(ToolOverrideState.inherit.label(defaultEffective: nil) == "Default")
        #expect(ToolOverrideState.enabled.label(defaultEffective: false) == "On")
        #expect(ToolOverrideState.disabled.label(defaultEffective: true) == "Off")
    }

    @Test("a phone tool offers only Default and Off, because a project cannot turn one on")
    func phoneToolOffersOnlyDefaultAndOff() {
        #expect(ToolOverrideState.options(forExecutor: "phone") == [.inherit, .disabled])
        #expect(ToolOverrideState.options(forExecutor: "mac") == [.inherit, .enabled, .disabled])
        #expect(
            ToolOverrideRow.phoneToolNote
                == "Phone tools follow the phone's setting; a project can only turn them off."
        )
    }

    @Test("the override editor says why a tool is off on this Mac, and only then")
    func overrideRowNamesAnUnavailableTool() {
        func entry(_ reason: String?) -> ToolCatalogEntry {
            makeToolEntry("web_search", risk: .low, unavailableReason: reason)
        }

        #expect(
            ToolOverrideRow.unavailableNote(entry("no_search_backend"))
                == "Off on this Mac until a SearXNG URL is set in Settings and the orchestrator restarts."
        )
        #expect(ToolOverrideRow.unavailableNote(entry("other")) == "Not available on this Mac right now.")
        #expect(ToolOverrideRow.unavailableNote(entry(nil)) == nil)
    }

    @Test("an override state round-trips through its stored map value")
    func overrideStateRoundTrip() {
        for state in ToolOverrideState.allCases {
            #expect(ToolOverrideState.from(state.storedValue) == state)
        }
        #expect(ToolOverrideState.from(nil) == .inherit)
    }
}
