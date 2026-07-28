// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import Foundation
@testable import OrchestratorClient
import XCTest

/// The memory management half of the data-plane client (`docs/specs/memory.md`
/// section 7): the flat `{"data": [...]}` listing, the create, the coupled scope edit,
/// and the hard forget.
final class OrchestratorMemoriesTests: XCTestCase {
    private func makeClient(_ transport: FakeHTTPTransport) -> OrchestratorClient {
        OrchestratorClient(
            endpoint: OrchestratorEndpoint(baseURL: URL(string: "http://127.0.0.1:8000")!),
            peer: StaticPeerIdentity("d75ae0"),
            transport: transport
        )
    }

    /// One stored memory as the wire renders it (memory.md section 1.3).
    private func memoryJSON(
        id: String = "m1",
        scope: String = "global",
        projectID: String = "null",
        pinned: Bool = false
    ) -> String {
        #"""
        {"id":"\#(id)","scope":"\#(scope)","project_id":\#(projectID),
        "content":"Prefers metric units.","source":"user",
        "embedding_model":"embeddinggemma:300m@1","created_at":1.0,"updated_at":2.0,
        "last_used_at":null,"use_count":0,"pinned":\#(pinned)}
        """#
    }

    func testListMemoriesDecodesTheFlatEnvelope() async throws {
        let transport = FakeHTTPTransport(responses: [.json(#"{"data":[\#(memoryJSON())]}"#)])

        let memories = try await makeClient(transport).listMemories()

        XCTAssertEqual(memories.count, 1)
        let memory = try XCTUnwrap(memories.first)
        XCTAssertEqual(memory.id, "m1")
        XCTAssertEqual(memory.scope, .global)
        XCTAssertNil(memory.projectID)
        XCTAssertEqual(memory.source, .user)
        XCTAssertEqual(memory.embeddingModel, "embeddinggemma:300m@1")
        XCTAssertNil(memory.lastUsedAt)
        XCTAssertFalse(memory.pinned)
        let recorded = await transport.requests()
        let request = try XCTUnwrap(recorded.first)
        XCTAssertEqual(request.httpMethod, "GET")
        XCTAssertEqual(request.url?.path, "/v1/memories")
        // Unfiltered: the management listing is not paginated, and no scope narrows it.
        XCTAssertNil(request.url?.query)
    }

    func testListMemoriesScopedToAProjectSendsBothFilters() async throws {
        let transport = FakeHTTPTransport(responses: [.json(#"{"data":[]}"#)])

        _ = try await makeClient(transport).listMemories(filter: .project("p1"))

        let recorded = await transport.requests()
        let request = try XCTUnwrap(recorded.first)
        let query = try XCTUnwrap(request.url?.query)
        XCTAssertTrue(query.contains("scope=project"), "unexpected query: \(query)")
        XCTAssertTrue(query.contains("project_id=p1"), "unexpected query: \(query)")
    }

    func testListGlobalMemoriesSendsOnlyTheScopeFilter() async throws {
        let transport = FakeHTTPTransport(responses: [.json(#"{"data":[]}"#)])

        _ = try await makeClient(transport).listMemories(filter: .global)

        let recorded = await transport.requests()
        let request = try XCTUnwrap(recorded.first)
        XCTAssertEqual(request.url?.query, "scope=global")
    }

    func testCreateMemorySendsTheScopeCoupledBody() async throws {
        let transport = FakeHTTPTransport(responses: [
            .json(memoryJSON(scope: "project", projectID: #""p1""#), status: 201),
        ])

        let memory = try await makeClient(transport)
            .createMemory(content: "Deploy window is Tuesdays.", scope: .project("p1"))

        XCTAssertEqual(memory.scope, .project)
        XCTAssertEqual(memory.projectID, "p1")
        let recorded = await transport.requests()
        let request = try XCTUnwrap(recorded.first)
        XCTAssertEqual(request.httpMethod, "POST")
        XCTAssertEqual(request.url?.path, "/v1/memories")
        let body = try XCTUnwrap(request.httpBody.flatMap { String(data: $0, encoding: .utf8) })
        XCTAssertTrue(body.contains(#""scope":"project""#), "unexpected body: \(body)")
        XCTAssertTrue(body.contains(#""project_id":"p1""#), "unexpected body: \(body)")
        // The user typed it, so it is a user memory, and the client never embeds.
        XCTAssertTrue(body.contains(#""source":"user""#), "unexpected body: \(body)")
        XCTAssertFalse(body.contains("embedding"), "unexpected body: \(body)")
    }

    func testCreateGlobalMemoryOmitsTheProjectID() async throws {
        let transport = FakeHTTPTransport(responses: [.json(memoryJSON(), status: 201)])

        _ = try await makeClient(transport).createMemory(content: "Prefers 24-hour time.", scope: .global)

        let recorded = await transport.requests()
        let request = try XCTUnwrap(recorded.first)
        let body = try XCTUnwrap(request.httpBody.flatMap { String(data: $0, encoding: .utf8) })
        XCTAssertTrue(body.contains(#""scope":"global""#), "unexpected body: \(body)")
        // A global memory carries no project; sending one is a 422 coupling fault.
        XCTAssertFalse(body.contains("project_id"), "unexpected body: \(body)")
    }

    func testUpdateMemorySendsOnlyTheEditedFields() async throws {
        let transport = FakeHTTPTransport(responses: [.json(memoryJSON(pinned: true))])

        let memory = try await makeClient(transport)
            .updateMemory(id: "m1", edit: MemoryEdit(pinned: true))

        XCTAssertTrue(memory.pinned)
        let recorded = await transport.requests()
        let request = try XCTUnwrap(recorded.first)
        XCTAssertEqual(request.httpMethod, "PATCH")
        XCTAssertEqual(request.url?.path, "/v1/memories/m1")
        let body = try XCTUnwrap(request.httpBody.flatMap { String(data: $0, encoding: .utf8) })
        XCTAssertTrue(body.contains(#""pinned":true"#), "unexpected body: \(body)")
        XCTAssertFalse(body.contains("content"), "unexpected body: \(body)")
        XCTAssertFalse(body.contains("scope"), "unexpected body: \(body)")
    }

    func testMovingAMemoryIntoAProjectSendsScopeAndProjectTogether() async throws {
        let transport = FakeHTTPTransport(responses: [
            .json(memoryJSON(scope: "project", projectID: #""p2""#)),
        ])

        _ = try await makeClient(transport)
            .updateMemory(id: "m1", edit: MemoryEdit(scope: .project("p2")))

        let recorded = await transport.requests()
        let request = try XCTUnwrap(recorded.first)
        let body = try XCTUnwrap(request.httpBody.flatMap { String(data: $0, encoding: .utf8) })
        XCTAssertTrue(body.contains(#""scope":"project""#), "unexpected body: \(body)")
        XCTAssertTrue(body.contains(#""project_id":"p2""#), "unexpected body: \(body)")
    }

    func testMovingAMemoryToGlobalOmitsTheProjectID() async throws {
        let transport = FakeHTTPTransport(responses: [.json(memoryJSON())])

        _ = try await makeClient(transport)
            .updateMemory(id: "m1", edit: MemoryEdit(scope: .global))

        let recorded = await transport.requests()
        let request = try XCTUnwrap(recorded.first)
        let body = try XCTUnwrap(request.httpBody.flatMap { String(data: $0, encoding: .utf8) })
        // The server clears the project when the scope flips to global with no
        // project_id present, which is the only way this edit can be expressed.
        XCTAssertTrue(body.contains(#""scope":"global""#), "unexpected body: \(body)")
        XCTAssertFalse(body.contains("project_id"), "unexpected body: \(body)")
    }

    func testAnEmptyEditIsRecognizedWithoutASendAttempt() {
        XCTAssertTrue(MemoryEdit().isEmpty)
        XCTAssertFalse(MemoryEdit(content: "x").isEmpty)
        XCTAssertFalse(MemoryEdit(scope: .global).isEmpty)
        XCTAssertFalse(MemoryEdit(pinned: false).isEmpty)
    }

    func testDeleteMemoryAcceptsAnEmptyNoContentBody() async throws {
        let transport = FakeHTTPTransport(responses: [.empty(status: 204)])

        try await makeClient(transport).deleteMemory(id: "m1")

        let recorded = await transport.requests()
        let request = try XCTUnwrap(recorded.first)
        XCTAssertEqual(request.httpMethod, "DELETE")
        XCTAssertEqual(request.url?.path, "/v1/memories/m1")
    }

    func testDeleteMemorySurfacesTheErrorEnvelope() async throws {
        let transport = FakeHTTPTransport(responses: [
            .json(
                #"{"error":{"message":"unknown memory: m1","type":"not_found","#
                    + #""param":"id","code":"not_found"}}"#,
                status: 404
            ),
        ])

        do {
            try await makeClient(transport).deleteMemory(id: "m1")
            XCTFail("expected the 404 to throw")
        } catch let OrchestratorError.api(status, message, _, _, code) {
            XCTAssertEqual(status, 404)
            XCTAssertEqual(message, "unknown memory: m1")
            XCTAssertEqual(code, "not_found")
        }
    }

    func testCreateMemorySurfacesTheCouplingValidationCode() async throws {
        let transport = FakeHTTPTransport(responses: [
            .json(
                #"{"error":{"message":"a project memory needs a project_id","#
                    + #""type":"invalid_request_error","param":"scope","#
                    + #""code":"scope_project_coupled"}}"#,
                status: 422
            ),
        ])

        do {
            _ = try await makeClient(transport).createMemory(content: "x", scope: .global)
            XCTFail("expected the 422 to throw")
        } catch let OrchestratorError.api(status, _, _, param, code) {
            XCTAssertEqual(status, 422)
            XCTAssertEqual(param, "scope")
            XCTAssertEqual(code, "scope_project_coupled")
        }
    }

    func testAnUnknownSourceDecodesAsAKnownUnknown() async throws {
        let transport = FakeHTTPTransport(responses: [
            .json(#"{"data":[\#(memoryJSON().replacingOccurrences(of: #""user""#, with: #""distilled""#))]}"#),
        ])

        let memories = try await makeClient(transport).listMemories()

        // A newer orchestrator adding a source must not make the whole listing
        // undecodable, the same rule the tool-risk tier already follows.
        XCTAssertEqual(memories.first?.source, .unknown)
    }
}
