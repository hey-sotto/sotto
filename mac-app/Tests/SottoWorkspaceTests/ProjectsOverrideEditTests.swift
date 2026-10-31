// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import OrchestratorClient
@testable import SottoWorkspace
import Testing

/// What the override editor resends when one tool changes.
@MainActor
@Suite("Project override edits")
struct ProjectsOverrideEditTests {
    @Test("editing a tool drops an override the catalog does not list, which the server would refuse")
    func unknownOverrideKeysAreNotResent() async {
        let service = FakeProjectsService()
        service.projects = [makeProject("a", toolOverrides: ["ghost_tool": true, "place_call": false])]
        service.tools = [makeTool("place_call"), makeTool("web_search", executor: "mac")]
        let model = ProjectsModel(service: service)
        await model.load()

        await model.setOverride(tool: "web_search", to: .enabled)

        #expect(service.edits.first?.edit.toolOverrides == ["place_call": false, "web_search": true])
    }
}
