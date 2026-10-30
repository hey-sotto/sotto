// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import Foundation
@testable import OrchestratorClient
import XCTest

/// Exercises the data-plane client against a scripted transport, so every request
/// shape, response decode, and error mapping is covered without a live orchestrator.
/// The shapes mirror `docs/specs/data-and-rest.md` sections 3 and 4 and the error
/// envelope of `docs/specs/api.md` section 9.
final class OrchestratorClientTests: XCTestCase {
    func testLoopbackEndpointFollowsTheConfiguredPort() throws {
        // The orchestrator's port is operator-editable in the mac-app, and the app's own
        // clients talk to it on loopback. Hardcoding 8000 here would leave every surface
        // (Chats, Projects, Memory, Models, the tool catalog) dialing a closed port the
        // moment somebody moved it.
        let moved = OrchestratorEndpoint.loopback(port: 8123)
        XCTAssertEqual(try moved.url(path: "/v1/chats").absoluteString, "http://127.0.0.1:8123/v1/chats")

        let standard = OrchestratorEndpoint.loopback(port: 8000)
        XCTAssertEqual(standard.baseURL, OrchestratorConstants.defaultBaseURL)
    }

    private func makeClient(_ transport: FakeHTTPTransport, peer: String = "d75ae0") -> OrchestratorClient {
        OrchestratorClient(
            endpoint: OrchestratorEndpoint(baseURL: URL(string: "http://127.0.0.1:8000")!),
            peer: StaticPeerIdentity(peer),
            transport: transport
        )
    }

    func testHealthDecodesStatusAndVersion() async throws {
        let transport = FakeHTTPTransport(responses: [
            .json(#"{"status":"ok","version":"0.3.1"}"#),
        ])

        let health = try await makeClient(transport).health()

        XCTAssertEqual(health.status, "ok")
        XCTAssertEqual(health.version, "0.3.1")
        let recorded = await transport.requests()
        let request = try XCTUnwrap(recorded.first)
        XCTAssertEqual(request.url?.path, "/health")
        XCTAssertEqual(request.httpMethod, "GET")
    }

    func testEveryRequestStampsThePeerHeader() async throws {
        let transport = FakeHTTPTransport(responses: [.json(#"{"items":[],"next_cursor":null}"#)])

        _ = try await makeClient(transport, peer: "abc123").listProjects()

        let recorded = await transport.requests()
        let request = try XCTUnwrap(recorded.first)
        XCTAssertEqual(request.value(forHTTPHeaderField: OrchestratorConstants.peerHeader), "abc123")
    }

    func testListProjectsDecodesAPageAndItsCursor() async throws {
        let transport = FakeHTTPTransport(responses: [
            .json(#"""
            {"items":[{"id":"p1","name":"Work","instructions":null,"tool_overrides":{"send_sms":true},
            "memory_overrides":{},"created_at":1719400000.0}],"next_cursor":"eyJ0IjoxfQ=="}
            """#),
        ])

        let page = try await makeClient(transport).listProjects(limit: 10)

        XCTAssertEqual(page.items.count, 1)
        XCTAssertEqual(page.items.first?.id, "p1")
        XCTAssertEqual(page.items.first?.name, "Work")
        XCTAssertEqual(page.items.first?.toolOverrides, ["send_sms": true])
        XCTAssertEqual(page.nextCursor, "eyJ0IjoxfQ==")
        let recorded = await transport.requests()
        let request = try XCTUnwrap(recorded.first)
        XCTAssertEqual(request.url?.path, "/v1/projects")
        XCTAssertEqual(request.url?.query, "limit=10")
    }

    func testCreateProjectPostsTheBody() async throws {
        let transport = FakeHTTPTransport(responses: [
            .json(
                #"{"id":"p1","name":"Work","instructions":"Be terse.","#
                    + #""tool_overrides":{},"memory_overrides":{},"created_at":1.0}"#,
                status: 201
            ),
        ])

        let project = try await makeClient(transport).createProject(name: "Work", instructions: "Be terse.")

        XCTAssertEqual(project.instructions, "Be terse.")
        let recorded = await transport.requests()
        let request = try XCTUnwrap(recorded.first)
        XCTAssertEqual(request.httpMethod, "POST")
        let body = try XCTUnwrap(request.httpBody.flatMap { String(data: $0, encoding: .utf8) })
        XCTAssertTrue(body.contains(#""name":"Work""#), "unexpected body: \(body)")
    }

    func testListChatsScopesToAProject() async throws {
        let transport = FakeHTTPTransport(responses: [.json(#"{"items":[],"next_cursor":null}"#)])

        _ = try await makeClient(transport).listChats(filter: .project("p1"))

        let recorded = await transport.requests()
        let request = try XCTUnwrap(recorded.first)
        XCTAssertEqual(request.url?.query, "project_id=p1&limit=50")
    }

    func testListChatsScopesToProjectLessChatsWithTheNoneLiteral() async throws {
        let transport = FakeHTTPTransport(responses: [.json(#"{"items":[],"next_cursor":null}"#)])

        _ = try await makeClient(transport).listChats(filter: .projectLess)

        let recorded = await transport.requests()
        let request = try XCTUnwrap(recorded.first)
        XCTAssertEqual(request.url?.query, "project_id=none&limit=50")
    }

    func testListChatsUnfilteredOmitsTheProjectParam() async throws {
        let transport = FakeHTTPTransport(responses: [.json(#"{"items":[],"next_cursor":null}"#)])

        _ = try await makeClient(transport).listChats()

        let recorded = await transport.requests()
        let request = try XCTUnwrap(recorded.first)
        XCTAssertEqual(request.url?.query, "limit=50")
    }

    func testRenameChatPatchesTheTitle() async throws {
        let transport = FakeHTTPTransport(responses: [
            .json(#"{"id":"c1","project_id":null,"title":"Groceries","created_at":2.0}"#),
        ])

        let chat = try await makeClient(transport).renameChat(id: "c1", title: "Groceries")

        XCTAssertEqual(chat.title, "Groceries")
        XCTAssertNil(chat.projectID)
        let recorded = await transport.requests()
        let request = try XCTUnwrap(recorded.first)
        XCTAssertEqual(request.httpMethod, "PATCH")
        XCTAssertEqual(request.url?.path, "/v1/chats/c1")
    }

    func testDeleteChatAcceptsAnEmptyNoContentBody() async throws {
        let transport = FakeHTTPTransport(responses: [.empty(status: 204)])

        try await makeClient(transport).deleteChat(id: "c1")

        let recorded = await transport.requests()
        let request = try XCTUnwrap(recorded.first)
        XCTAssertEqual(request.httpMethod, "DELETE")
    }

    func testPathComponentsArePercentEncoded() async throws {
        let transport = FakeHTTPTransport(responses: [.empty(status: 204)])

        try await makeClient(transport).deleteChat(id: "a b/c")

        let recorded = await transport.requests()
        let request = try XCTUnwrap(recorded.first)
        XCTAssertEqual(request.url?.absoluteString, "http://127.0.0.1:8000/v1/chats/a%20b%2Fc")
    }

    func testListMessagesDecodesInOrder() async throws {
        let transport = FakeHTTPTransport(responses: [
            .json(#"""
            {"items":[{"id":"m1","chat_id":"c1","role":"user","content":"hi","created_at":1.0},
            {"id":"m2","chat_id":"c1","role":"assistant","content":"hello","created_at":2.0}],"next_cursor":null}
            """#),
        ])

        let page = try await makeClient(transport).listMessages(chatID: "c1")

        XCTAssertEqual(page.items.map(\.role), ["user", "assistant"])
        XCTAssertNil(page.nextCursor)
    }

    func testErrorEnvelopeIsSurfacedWithItsCode() async throws {
        let transport = FakeHTTPTransport(responses: [
            .json(
                #"{"error":{"message":"unknown chat: c9","type":"not_found","param":"chat_id","code":"not_found"}}"#,
                status: 404
            ),
        ])

        do {
            _ = try await makeClient(transport).chat(id: "c9")
            XCTFail("expected the 404 envelope to throw")
        } catch let error as OrchestratorError {
            XCTAssertEqual(
                error,
                .api(status: 404, message: "unknown chat: c9", type: "not_found", param: "chat_id", code: "not_found")
            )
        }
    }

    func testNonEnvelopeFailureStillThrowsWithItsStatus() async throws {
        let transport = FakeHTTPTransport(responses: [.body("<html>502</html>", status: 502)])

        do {
            _ = try await makeClient(transport).health()
            XCTFail("expected a non-envelope failure to throw")
        } catch let error as OrchestratorError {
            guard case let .api(status, _, _, _, code) = error else {
                return XCTFail("expected an api error, got \(error)")
            }
            XCTAssertEqual(status, 502)
            XCTAssertNil(code)
        }
    }

    func testMalformedSuccessBodyIsReportedAsMalformed() async throws {
        let transport = FakeHTTPTransport(responses: [.body("not json", status: 200)])

        do {
            _ = try await makeClient(transport).health()
            XCTFail("expected a malformed body to throw")
        } catch let error as OrchestratorError {
            guard case .malformedResponse = error else {
                return XCTFail("expected a malformedResponse error, got \(error)")
            }
        }
    }

    func testCompleteReturnsTheAggregatedReplyAndTheEchoedIds() async throws {
        let transport = FakeHTTPTransport(responses: [
            .json(#"""
            {"id":"cmpl-1","object":"chat.completion","created":1,"model":"gemma4:26b-mlx",
             "choices":[{"index":0,"message":{"role":"assistant","content":"Three items."},"finish_reason":"stop"}],
             "usage":{"prompt_tokens":9,"completion_tokens":3,"total_tokens":12},
             "project_id":"p1","chat_id":"c1"}
            """#),
        ])

        let completion = try await makeClient(transport)
            .complete(ChatCompletionRequest(model: "sotto", messages: [.user("what is left?")]))

        XCTAssertEqual(completion.choices.first?.message.content, "Three items.")
        // The request names "sotto"; the response names the backend tag that served it.
        XCTAssertEqual(completion.model, "gemma4:26b-mlx")
        XCTAssertEqual(completion.usage?.totalTokens, 12)
        // The echoed ids are the binding a caller must persist (api.md 7.4): without
        // them a turn sent with no chat_id strands a fresh chat on every request.
        XCTAssertEqual(completion.projectID, "p1")
        XCTAssertEqual(completion.chatID, "c1")
        let recorded = await transport.requests()
        let request = try XCTUnwrap(recorded.first)
        XCTAssertEqual(request.url?.path, "/v1/chat/completions")
        let body = try XCTUnwrap(request.httpBody.flatMap { String(data: $0, encoding: .utf8) })
        XCTAssertTrue(body.contains(#""stream":false"#), "unexpected body: \(body)")
        XCTAssertTrue(body.contains(#""model":"sotto""#), "unexpected body: \(body)")
    }

    func testHealthDoesNotDependOnTheSidecar() async throws {
        // /health is exempt from the orchestrator's peer check, so a stopped sidecar
        // must not make a live orchestrator look down.
        let transport = FakeHTTPTransport(responses: [.json(#"{"status":"ok","version":"0.3.1"}"#)])
        let client = try OrchestratorClient(
            endpoint: OrchestratorEndpoint(baseURL: XCTUnwrap(URL(string: "http://127.0.0.1:8000"))),
            peer: FailingPeerIdentity(),
            transport: transport
        )

        let health = try await client.health()

        XCTAssertEqual(health.status, "ok")
        let recorded = await transport.requests()
        let request = try XCTUnwrap(recorded.first)
        XCTAssertNil(request.value(forHTTPHeaderField: OrchestratorConstants.peerHeader))
    }

    func testAPeerIdentityFailureSurfacesAsAnOrchestratorError() async throws {
        let transport = FakeHTTPTransport(responses: [.json(#"{"items":[],"next_cursor":null}"#)])
        let client = try OrchestratorClient(
            endpoint: OrchestratorEndpoint(baseURL: XCTUnwrap(URL(string: "http://127.0.0.1:8000"))),
            peer: FailingPeerIdentity(),
            transport: transport
        )

        do {
            _ = try await client.listProjects()
            XCTFail("expected the peer failure to throw")
        } catch let error as OrchestratorError {
            guard case .transport = error else {
                return XCTFail("expected a transport error, got \(error)")
            }
        }
    }

    func testRoutingExtensionsRideTheCompletionBody() async throws {
        let transport = FakeHTTPTransport(responses: [
            .json(#"{"id":"x","object":"chat.completion","created":1,"model":"gemma4:26b-mlx","choices":[]}"#),
        ])

        _ = try await makeClient(transport).complete(
            ChatCompletionRequest(
                model: "sotto",
                messages: [.user("hi")],
                projectID: "p1",
                chatID: "c1"
            )
        )

        let recorded = await transport.requests()
        let request = try XCTUnwrap(recorded.first)
        let body = try XCTUnwrap(request.httpBody.flatMap { String(data: $0, encoding: .utf8) })
        XCTAssertTrue(body.contains(#""project_id":"p1""#), "unexpected body: \(body)")
        XCTAssertTrue(body.contains(#""chat_id":"c1""#), "unexpected body: \(body)")
    }
}

/// A peer provider that always fails, standing in for a stopped sidecar.
private struct FailingPeerIdentity: PeerIdentityProvider {
    struct Unreachable: Error {}

    func peerIdentity() async throws -> String {
        throw Unreachable()
    }
}
