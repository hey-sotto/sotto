// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import Foundation
import OrchestratorClient
@testable import SottoWorkspace
import Testing

@Suite("Orchestrator chats service")
struct OrchestratorChatsServiceTests {
    /// A client wired to a scripted transport, with a fixed peer identity.
    private func makeClient(_ transport: ScriptedTransport) -> OrchestratorClient {
        OrchestratorClient(peer: StaticPeerIdentity("mac"), transport: transport)
    }

    @Test("a chat listing follows next_cursor until the store is exhausted")
    func chatsFollowCursor() async throws {
        let transport = ScriptedTransport(json: [
            """
            {"items": [{"id": "a", "project_id": null, "title": "One", "created_at": 2.0}],
             "next_cursor": "cur-1"}
            """,
            """
            {"items": [{"id": "b", "project_id": null, "title": null, "created_at": 1.0}],
             "next_cursor": null}
            """,
        ])
        let service = OrchestratorChatsService(client: makeClient(transport))

        let chats = try await service.chats()

        #expect(chats.map(\.id) == ["a", "b"])
        #expect(transport.urls.count == 2)
        // One read feeds Pinned, Recents, and Voice commands, so it asks for both.
        #expect(transport.urls.allSatisfy { $0.query?.contains("hidden=any") == true })
        #expect(transport.urls[0].query?.contains("cursor") == false)
        #expect(transport.urls[1].query?.contains("cursor=cur-1") == true)
    }

    @Test("a transcript is read forward, oldest first, across pages")
    func messagesFollowCursor() async throws {
        let transport = ScriptedTransport(json: [
            """
            {"items": [{"id": "m1", "chat_id": "a", "role": "user", "content": "one",
             "created_at": 1.0}], "next_cursor": "cur-1"}
            """,
            """
            {"items": [{"id": "m2", "chat_id": "a", "role": "assistant", "content": "two",
             "created_at": 2.0}], "next_cursor": null}
            """,
        ])
        let service = OrchestratorChatsService(client: makeClient(transport))

        let messages = try await service.messages(chatID: "a")

        #expect(messages.map(\.content) == ["one", "two"])
        #expect(transport.urls.allSatisfy { $0.path == "/v1/chats/a/messages" })
    }

    @Test("a listing stops at the page cap rather than paging forever")
    func listingStopsAtPageCap() async throws {
        let page = """
        {"items": [{"id": "a", "project_id": null, "title": null, "created_at": 1.0}],
         "next_cursor": "more"}
        """
        let bodies = Array(repeating: page, count: OrchestratorChatsService.maxPages + 5)
        let transport = ScriptedTransport(json: bodies)
        let service = OrchestratorChatsService(client: makeClient(transport))

        let chats = try await service.chats()

        #expect(chats.count == OrchestratorChatsService.maxPages)
        #expect(transport.urls.count == OrchestratorChatsService.maxPages)
    }

    @Test("an empty chat lists no messages and makes exactly one call")
    func emptyTranscript() async throws {
        let transport = ScriptedTransport(json: ["""
        {"items": [], "next_cursor": null}
        """])
        let service = OrchestratorChatsService(client: makeClient(transport))

        let messages = try await service.messages(chatID: "a")

        #expect(messages.isEmpty)
        #expect(transport.urls.count == 1)
    }

    @Test("delete and rename forward to the REST surface")
    func deleteAndRename() async throws {
        let transport = ScriptedTransport(json: ["""
        {"id": "a", "project_id": null, "title": "Renamed", "created_at": 1.0}
        """])
        let service = OrchestratorChatsService(client: makeClient(transport))

        let renamed = try await service.renameChat(id: "a", title: "Renamed")
        try await service.deleteChat(id: "a")

        #expect(renamed.title == "Renamed")
        #expect(transport.urls.map(\.path) == ["/v1/chats/a", "/v1/chats/a"])
        // The verbs matter as much as the paths: the two calls share a route, so
        // asserting only the path would pass with them swapped.
        #expect(transport.methods == ["PATCH", "DELETE"])
    }
}
