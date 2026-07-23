// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import OrchestratorClient
import SottoDesign
@testable import SottoWorkspace
import Testing

@Suite("Memory presentation")
struct MemoryPresentationTests {
    @Test("a global memory says where it is visible, not which project it is not in")
    func globalScopeLabel() {
        #expect(MemoryListRow.scopeLabel(makeMemory("a"), projectName: { _ in nil }) == "Everywhere")
    }

    @Test("a project memory is labelled with the project it is walled into")
    func projectScopeLabel() {
        let memory = makeMemory("a", scope: .project, projectID: "p1")

        #expect(MemoryListRow.scopeLabel(memory) { $0 == "p1" ? "Work" : nil } == "Work")
    }

    @Test("a memory whose project is gone says so rather than showing a raw id")
    func orphanedProjectScopeLabel() {
        // The project cascade is not atomic across the two stores (data-and-rest.md
        // 4.12), so this row is reachable and this pane is where it gets forgotten.
        let memory = makeMemory("a", scope: .project, projectID: "gone")

        #expect(MemoryListRow.scopeLabel(memory, projectName: { _ in nil }) == "A deleted project")
    }

    @Test("an unresolvable project is what marks a memory as orphaned, nothing else")
    func orphanDetection() {
        let scoped = makeMemory("a", scope: .project, projectID: "p1")

        #expect(MemoryDetailView.isOrphaned(scoped) { $0 == "p1" ? "Work" : nil } == false)
        #expect(MemoryDetailView.isOrphaned(scoped, projectName: { _ in nil }))
        // A global memory has no project to lose, so it is never orphaned, even while
        // the project list is empty (a failed or not-yet-finished projects read).
        #expect(MemoryDetailView.isOrphaned(makeMemory("b"), projectName: { _ in nil }) == false)
    }

    @Test("usage reads as never used until it has actually been recalled")
    func usageSummary() {
        #expect(MemoryListRow.usageSummary(makeMemory("a")) == "Never recalled")
        #expect(MemoryListRow.usageSummary(makeMemory("a", useCount: 1)) == "Recalled once")
        #expect(MemoryListRow.usageSummary(makeMemory("a", useCount: 4)) == "Recalled 4 times")
    }

    @Test("the source is named for a human, and an unknown one is not dressed up")
    func sourceLabels() {
        #expect(MemoryDetailView.sourceLabel(.user) == "You added this")
        #expect(MemoryDetailView.sourceLabel(.assistant) == "Sotto suggested it, you confirmed")
        #expect(MemoryDetailView.sourceLabel(.import) == "Imported")
        #expect(MemoryDetailView.sourceLabel(.unknown) == "Added some other way")
    }

    @Test("a stale vector is called out, because it changes what recall can find")
    func embeddingFreshness() {
        #expect(MemoryDetailView.isAwaitingReembed(makeMemory("a")) == false)
        let stale = Memory(id: "b", scope: .global, projectID: nil, content: "x", embeddingModel: "")

        #expect(MemoryDetailView.isAwaitingReembed(stale))
    }

    @Test("the scope tint separates walled-off memories from ones that follow you around")
    func scopeTints() {
        #expect(MemoryListRow.scopeTint(.global) == SottoColor.amber)
        #expect(MemoryListRow.scopeTint(.project) == SottoColor.teal)
    }
}
