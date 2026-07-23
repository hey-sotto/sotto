// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import Foundation
@testable import OrchestratorClient
import XCTest

/// The project-mutation and tool-catalog half of the data-plane client: the partial
/// update of `docs/specs/data-and-rest.md` section 4.11, the delete of section 4.12, and
/// the catalog read of `docs/specs/tools.md` section 4.5.
final class OrchestratorProjectsTests: XCTestCase {
    private func makeClient(_ transport: FakeHTTPTransport, peer: String = "d75ae0") -> OrchestratorClient {
        OrchestratorClient(
            endpoint: OrchestratorEndpoint(baseURL: URL(string: "http://127.0.0.1:8000")!),
            peer: StaticPeerIdentity(peer),
            transport: transport
        )
    }

    func testUpdateProjectSendsOnlyTheEditedFields() async throws {
        let transport = FakeHTTPTransport(responses: [
            .json(
                #"{"id":"p1","name":"Planning Work","instructions":"Be terse.","#
                    + #""tool_overrides":{},"memory_overrides":{},"created_at":1.0}"#
            ),
        ])

        let project = try await makeClient(transport)
            .updateProject(id: "p1", edit: ProjectEdit(name: "Planning Work"))

        XCTAssertEqual(project.name, "Planning Work")
        let recorded = await transport.requests()
        let request = try XCTUnwrap(recorded.first)
        XCTAssertEqual(request.httpMethod, "PATCH")
        XCTAssertEqual(request.url?.path, "/v1/projects/p1")
        let body = try XCTUnwrap(request.httpBody.flatMap { String(data: $0, encoding: .utf8) })
        XCTAssertTrue(body.contains(#""name":"Planning Work""#), "unexpected body: \(body)")
        // Untouched fields are absent, which is what leaves them unchanged (4.11).
        XCTAssertFalse(body.contains("instructions"), "unexpected body: \(body)")
        XCTAssertFalse(body.contains("tool_overrides"), "unexpected body: \(body)")
    }

    func testUpdateProjectClearsInstructionsWithAnExplicitNull() async throws {
        let transport = FakeHTTPTransport(responses: [
            .json(
                #"{"id":"p1","name":"P","instructions":null,"#
                    + #""tool_overrides":{},"memory_overrides":{},"created_at":1.0}"#
            ),
        ])

        let project = try await makeClient(transport)
            .updateProject(id: "p1", edit: ProjectEdit(instructions: .cleared))

        XCTAssertNil(project.instructions)
        let recorded = await transport.requests()
        let request = try XCTUnwrap(recorded.first)
        let body = try XCTUnwrap(request.httpBody.flatMap { String(data: $0, encoding: .utf8) })
        XCTAssertTrue(body.contains(#""instructions":null"#), "unexpected body: \(body)")
    }

    func testUpdateProjectSendsToolOverridesWholesale() async throws {
        let transport = FakeHTTPTransport(responses: [
            .json(
                #"{"id":"p1","name":"P","instructions":null,"#
                    + #""tool_overrides":{"send_sms":true},"memory_overrides":{},"created_at":1.0}"#
            ),
        ])

        let project = try await makeClient(transport)
            .updateProject(id: "p1", edit: ProjectEdit(toolOverrides: ["send_sms": true]))

        XCTAssertEqual(project.toolOverrides, ["send_sms": true])
        let recorded = await transport.requests()
        let request = try XCTUnwrap(recorded.first)
        let body = try XCTUnwrap(request.httpBody.flatMap { String(data: $0, encoding: .utf8) })
        XCTAssertTrue(body.contains(#""tool_overrides""#), "unexpected body: \(body)")
        XCTAssertFalse(body.contains(#""name""#), "unexpected body: \(body)")
    }

    func testDeleteProjectAcceptsAnEmptyNoContentBody() async throws {
        let transport = FakeHTTPTransport(responses: [.empty(status: 204)])

        try await makeClient(transport).deleteProject(id: "p1")

        let recorded = await transport.requests()
        let request = try XCTUnwrap(recorded.first)
        XCTAssertEqual(request.httpMethod, "DELETE")
        XCTAssertEqual(request.url?.path, "/v1/projects/p1")
    }

    func testDeleteProjectSurfacesTheErrorEnvelope() async throws {
        let transport = FakeHTTPTransport(responses: [
            .json(
                #"{"error":{"message":"unknown project: p1","type":"not_found","#
                    + #""param":"project_id","code":"not_found"}}"#,
                status: 404
            ),
        ])

        do {
            try await makeClient(transport).deleteProject(id: "p1")
            XCTFail("expected the 404 to throw")
        } catch let OrchestratorError.api(status, message, _, _, code) {
            XCTAssertEqual(status, 404)
            XCTAssertEqual(message, "unknown project: p1")
            XCTAssertEqual(code, "not_found")
        }
    }

    func testListToolsDecodesTheCatalog() async throws {
        let transport = FakeHTTPTransport(responses: [
            .json(#"""
            {"tools":[{"name":"send_sms","display_name":"Send SMS","description":"Send a text.",
            "risk":"high","executor":"phone","backed_by":"android.permission.SEND_SMS",
            "capability":"sms"}]}
            """#),
        ])

        let tools = try await makeClient(transport).listTools()

        XCTAssertEqual(tools.count, 1)
        let tool = try XCTUnwrap(tools.first)
        XCTAssertEqual(tool.id, "send_sms")
        XCTAssertEqual(tool.displayName, "Send SMS")
        XCTAssertEqual(tool.risk, .high)
        XCTAssertEqual(tool.capability, "sms")
        let recorded = await transport.requests()
        let request = try XCTUnwrap(recorded.first)
        XCTAssertEqual(request.url?.path, "/v1/tools")
        XCTAssertEqual(request.httpMethod, "GET")
    }

    func testUnknownToolRiskDecodesAsAKnownUnknown() async throws {
        let transport = FakeHTTPTransport(responses: [
            .json(#"""
            {"tools":[{"name":"future_tool","display_name":"Future","description":"Later.",
            "risk":"catastrophic","executor":"mac","backed_by":"server","capability":null}]}
            """#),
        ])

        let tools = try await makeClient(transport).listTools()

        // A newer orchestrator adding a tier must not make the whole catalog undecodable.
        XCTAssertEqual(tools.first?.risk, .unknown)
        XCTAssertNil(tools.first?.capability)
    }
}
