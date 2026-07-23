// SPDX-License-Identifier: AGPL-3.0-or-later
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

    @Test("the no-override segment reads as off, which is what the loop actually does")
    func defaultStateIsLabelledHonestly() {
        // resolve_tools reads project.tool_overrides with .get(name, False), so an
        // absent override is off. Calling the segment "Inherit" would promise the
        // tools.md 4.2 scope layering, which is not on the live path yet.
        #expect(ToolOverrideState.inherit.label == "Default")
        #expect(ToolOverrideState.enabled.label == "On")
        #expect(ToolOverrideState.disabled.label == "Off")
    }

    @Test("an override state round-trips through its stored map value")
    func overrideStateRoundTrip() {
        for state in ToolOverrideState.allCases {
            #expect(ToolOverrideState.from(state.storedValue) == state)
        }
        #expect(ToolOverrideState.from(nil) == .inherit)
    }
}
