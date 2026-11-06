// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import Foundation
@testable import OrchestratorClient
import Testing

/// The chat-organization half of the data-plane client: the organization fields on a
/// chat and a project (`docs/specs/data-and-rest.md` 3.1, 3.2), the presence-keyed chat
/// patch (4.8), the hidden filter (4.5), the notes routes (4.13 to 4.15), and the warm
/// (4.16).
@Suite("Orchestrator chat organization")
struct OrchestratorChatOrganizationTests {
    private func makeClient(_ transport: FakeHTTPTransport) -> OrchestratorClient {
        OrchestratorClient(
            endpoint: OrchestratorEndpoint(baseURL: URL(string: "http://127.0.0.1:8000")!),
            peer: StaticPeerIdentity("d75ae0"),
            transport: transport
        )
    }

    private static let chatJSON = #"{"id":"c1","project_id":"p1","title":"Launch","created_at":1.0,"#
        + #""origin":"wake","hidden":true,"pinned":true,"shared":true,"#
        + #""last_activity_at":9.5,"user_turns":3}"#

    /// The body of the one request a test sent, as a JSON object.
    private func sentObject(_ transport: FakeHTTPTransport) async throws -> [String: Any] {
        let request = try #require(await transport.requests().first)
        let body = try #require(request.httpBody)
        return try #require(try JSONSerialization.jsonObject(with: body) as? [String: Any])
    }

    @Test("an update sends only the keys it was given")
    func updateChatSendsPresenceOnly() async throws {
        let transport = FakeHTTPTransport(responses: [.json(Self.chatJSON)])

        let chat = try await makeClient(transport).updateChat(id: "c1", pinned: true)

        #expect(chat.pinned)
        let request = try #require(await transport.requests().first)
        #expect(request.httpMethod == "PATCH")
        #expect(request.url?.path == "/v1/chats/c1")
        let object = try await sentObject(transport)
        #expect(Set(object.keys) == ["pinned"])
        #expect(object["pinned"] as? Bool == true)
    }

    @Test("keep, share, and move each send their own key, and a move names a project id")
    func updateChatCarriesEachFlag() async throws {
        let transport = FakeHTTPTransport(responses: [.json(Self.chatJSON)])

        _ = try await makeClient(transport).updateChat(id: "c1", hidden: false, shared: false, projectID: "p2")

        let object = try await sentObject(transport)
        #expect(Set(object.keys) == ["hidden", "shared", "project_id"])
        #expect(object["hidden"] as? Bool == false)
        #expect(object["shared"] as? Bool == false)
        #expect(object["project_id"] as? String == "p2")
    }

    @Test("an update with nothing to change reads the chat instead of sending an empty body")
    func emptyUpdateNeverPatches() async throws {
        let transport = FakeHTTPTransport(responses: [.json(Self.chatJSON)])

        _ = try await makeClient(transport).updateChat(id: "c1")

        let request = try #require(await transport.requests().first)
        #expect(request.httpMethod == "GET")
        #expect(request.httpBody == nil)
    }

    @Test("a rename sends an explicit title, and a clear sends an explicit null")
    func renameSendsExplicitTitle() async throws {
        let transport = FakeHTTPTransport(responses: [.json(Self.chatJSON), .json(Self.chatJSON)])
        let client = makeClient(transport)

        _ = try await client.renameChat(id: "c1", title: "Launch")
        _ = try await client.renameChat(id: "c1", title: nil)

        let requests = await transport.requests()
        let bodies = requests.compactMap { $0.httpBody.flatMap { String(data: $0, encoding: .utf8) } }
        #expect(bodies == [#"{"title":"Launch"}"#, #"{"title":null}"#])
    }

    @Test("a chat decodes its organization fields")
    func chatDecodesOrganization() async throws {
        let transport = FakeHTTPTransport(responses: [.json(Self.chatJSON)])

        let chat = try await makeClient(transport).chat(id: "c1")

        #expect(chat.origin == "wake")
        #expect(chat.hidden && chat.pinned && chat.shared)
        #expect(chat.lastActivityAt == 9.5)
        #expect(chat.userTurns == 3)
    }

    @Test("a chat from an older brain reads as an ordinary app chat")
    func chatDecodesWithoutOrganization() async throws {
        let transport = FakeHTTPTransport(responses: [
            .json(#"{"id":"c1","project_id":null,"title":null,"created_at":4.0}"#),
        ])

        let chat = try await makeClient(transport).chat(id: "c1")

        #expect(chat.origin == "app")
        #expect(!chat.hidden && !chat.pinned && !chat.shared)
        #expect(chat.lastActivityAt == 4.0)
        #expect(chat.userTurns == 0)
    }

    @Test("a project carries is_default")
    func projectDecodesIsDefault() async throws {
        let transport = FakeHTTPTransport(responses: [
            .json(#"{"id":"p0","name":"default","instructions":null,"tool_overrides":{},"#
                + #""memory_overrides":{},"created_at":1.0,"is_default":true}"#),
        ])

        let project = try await makeClient(transport).project(id: "p0")

        #expect(project.isDefault)
    }

    @Test("a listing can ask for hidden chats too")
    func listChatsSendsHiddenFilter() async throws {
        let transport = FakeHTTPTransport(responses: [
            .json(#"{"items":[],"next_cursor":null}"#),
            .json(#"{"items":[],"next_cursor":null}"#),
        ])
        let client = makeClient(transport)

        _ = try await client.listChats(visibility: .any)
        _ = try await client.listChats()

        let requests = await transport.requests()
        #expect(requests[0].url?.query?.contains("hidden=any") == true)
        #expect(requests[1].url?.query?.contains("hidden") == false)
    }

    @Test("warming a chat posts to its warm route and accepts an empty 202")
    func warmChatPosts() async throws {
        let transport = FakeHTTPTransport(responses: [.empty(status: 202)])

        try await makeClient(transport).warmChat(id: "c1")

        let request = try #require(await transport.requests().first)
        #expect(request.httpMethod == "POST")
        #expect(request.url?.path == "/v1/chats/c1/warm")
    }

    @Test("the notes view decodes the notes and the meter")
    func listNotesDecodes() async throws {
        let transport = FakeHTTPTransport(responses: [
            .json(#"{"notes":[{"id":"n1","project_id":"p1","chat_id":"c1","chat_title":"Launch","#
                + #""content":"The launch moved to June.","created_at":2.0,"updated_at":3.0,"#
                + #""owner_edited":true}],"tokens_used":41,"token_cap":600}"#),
        ])

        let view = try await makeClient(transport).listNotes(projectID: "p1")

        let request = try #require(await transport.requests().first)
        #expect(request.url?.path == "/v1/projects/p1/notes")
        #expect(view.tokensUsed == 41)
        #expect(view.tokenCap == 600)
        let note = try #require(view.notes.first)
        #expect(note.chatID == "c1")
        #expect(note.chatTitle == "Launch")
        #expect(note.ownerEdited)
        #expect(note.updatedAt == 3.0)
    }

    @Test("editing a note sends its content, and deleting one accepts a 204")
    func editAndDeleteNote() async throws {
        let transport = FakeHTTPTransport(responses: [
            .json(#"{"id":"n1","project_id":"p1","chat_id":null,"chat_title":null,"#
                + #""content":"Budget is fixed.","created_at":2.0,"updated_at":5.0,"owner_edited":true}"#),
            .empty(status: 204),
        ])
        let client = makeClient(transport)

        let note = try await client.editNote(id: "n1", content: "Budget is fixed.")
        try await client.deleteNote(id: "n1")

        #expect(note.content == "Budget is fixed.")
        let requests = await transport.requests()
        #expect(requests.map(\.httpMethod) == ["PATCH", "DELETE"])
        #expect(requests.map(\.url?.path) == ["/v1/notes/n1", "/v1/notes/n1"])
        let body = try #require(requests[0].httpBody.flatMap { String(data: $0, encoding: .utf8) })
        #expect(body == #"{"content":"Budget is fixed."}"#)
    }
}
