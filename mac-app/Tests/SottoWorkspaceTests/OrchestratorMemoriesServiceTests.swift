// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import Foundation
import OrchestratorClient
@testable import SottoWorkspace
import Testing

@Suite("Orchestrator memories service")
struct OrchestratorMemoriesServiceTests {
    /// A client wired to a scripted transport, with a fixed peer identity.
    private func makeClient(_ transport: ScriptedTransport) -> OrchestratorClient {
        OrchestratorClient(peer: StaticPeerIdentity("mac"), transport: transport)
    }

    /// One stored memory as the wire renders it (memory.md section 1.3).
    private func memoryJSON(id: String, scope: String = "global", projectID: String = "null") -> String {
        """
        {"id": "\(id)", "scope": "\(scope)", "project_id": \(projectID), "content": "A fact.",
         "source": "user", "embedding_model": "e@1", "created_at": 1.0, "updated_at": 2.0,
         "last_used_at": null, "use_count": 0, "pinned": false}
        """
    }

    @Test("the memory listing is read whole, in one call, with no cursor to follow")
    func memoryListingIsNotPaginated() async throws {
        let transport = ScriptedTransport(json: ["""
        {"data": [\(memoryJSON(id: "a")), \(memoryJSON(id: "b"))]}
        """])
        let service = OrchestratorMemoriesService(client: makeClient(transport))

        let memories = try await service.memories(filter: .all)

        #expect(memories.map(\.id) == ["a", "b"])
        // A flat envelope by contract (memory.md section 7): one call, no cursor.
        #expect(transport.urls.count == 1)
        #expect(transport.urls[0].path == "/v1/memories")
        #expect(transport.urls[0].query == nil)
    }

    @Test("a scoped listing sends the coupled scope and project filters")
    func scopedListing() async throws {
        let transport = ScriptedTransport(json: ["""
        {"data": [\(memoryJSON(id: "a", scope: "project", projectID: "\"p1\""))]}
        """])
        let service = OrchestratorMemoriesService(client: makeClient(transport))

        _ = try await service.memories(filter: .project("p1"))

        let query = try #require(transport.urls.first?.query)
        #expect(query.contains("scope=project"))
        #expect(query.contains("project_id=p1"))
    }

    @Test("the project listing behind the scope picker follows next_cursor")
    func projectsFollowCursor() async throws {
        let transport = ScriptedTransport(json: [
            """
            {"items": [{"id": "p1", "name": "Work", "instructions": null,
             "tool_overrides": {}, "created_at": 2.0}], "next_cursor": "cur-1"}
            """,
            """
            {"items": [{"id": "p2", "name": "Home", "instructions": null,
             "tool_overrides": {}, "created_at": 1.0}], "next_cursor": null}
            """,
        ])
        let service = OrchestratorMemoriesService(client: makeClient(transport))

        let projects = try await service.projects()

        #expect(projects.map(\.id) == ["p1", "p2"])
        #expect(transport.urls[1].query?.contains("cursor=cur-1") == true)
    }

    @Test("the project listing stops at the page cap rather than paging forever")
    func projectListingStopsAtPageCap() async throws {
        let page = """
        {"items": [{"id": "p", "name": "P", "instructions": null, "tool_overrides": {},
         "created_at": 1.0}], "next_cursor": "more"}
        """
        let bodies = Array(repeating: page, count: OrchestratorMemoriesService.maxPages + 5)
        let service = OrchestratorMemoriesService(client: makeClient(ScriptedTransport(json: bodies)))

        let projects = try await service.projects()

        #expect(projects.count == OrchestratorMemoriesService.maxPages)
    }

    @Test("create, edit, and forget forward to the memory routes with the right verbs")
    func writesForwardToTheRestSurface() async throws {
        let transport = ScriptedTransport(json: [
            memoryJSON(id: "a"),
            memoryJSON(id: "a"),
        ])
        let service = OrchestratorMemoriesService(client: makeClient(transport))

        _ = try await service.createMemory(content: "A fact.", scope: .global)
        _ = try await service.updateMemory(id: "a", edit: MemoryEdit(pinned: true))
        try await service.deleteMemory(id: "a")

        #expect(transport.urls.map(\.path) == ["/v1/memories", "/v1/memories/a", "/v1/memories/a"])
        // The verbs matter as much as the paths: the last two share a route, so
        // asserting only the path would pass with them swapped.
        #expect(transport.methods == ["POST", "PATCH", "DELETE"])
    }
}
