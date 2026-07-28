// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import Foundation
@testable import OrchestratorClient
import XCTest

/// The tool-policy write-through half of the data-plane client
/// (`docs/specs/tools.md` section 4.1, `PUT /v1/tools/policy`).
///
/// The Mac's Settings surface writes a global default the same way the phone writes a
/// toggle: one row, last-write-wins on `updated_at`. The timestamp is deliberately not
/// sent from here (the route stamps it at receipt), because the writer and the store
/// are the same machine and a clock skewed forward would make every later phone edit
/// lose.
final class OrchestratorToolPolicyTests: XCTestCase {
    private func makeClient(_ transport: FakeHTTPTransport) -> OrchestratorClient {
        OrchestratorClient(
            endpoint: OrchestratorEndpoint(baseURL: URL(string: "http://127.0.0.1:8000")!),
            peer: StaticPeerIdentity("d75ae0"),
            transport: transport
        )
    }

    func testSetToolPolicyPutsAGlobalRow() async throws {
        let transport = FakeHTTPTransport(responses: [
            .json(#"""
            {"tool_name":"send_sms","scope":"global","scope_id":null,"enabled":true,
            "confirm":null,"updated_at":1750000000.0}
            """#),
        ])

        let stored = try await makeClient(transport).setToolPolicy(tool: "send_sms", enabled: true)

        XCTAssertEqual(stored.toolName, "send_sms")
        XCTAssertEqual(stored.scope, "global")
        XCTAssertNil(stored.scopeID)
        XCTAssertTrue(stored.enabled)
        XCTAssertNil(stored.confirm)
        XCTAssertEqual(stored.updatedAt, 1_750_000_000.0)

        let recorded = await transport.requests()
        let request = try XCTUnwrap(recorded.first)
        XCTAssertEqual(request.url?.path, "/v1/tools/policy")
        XCTAssertEqual(request.httpMethod, "PUT")
        XCTAssertEqual(request.value(forHTTPHeaderField: "X-Sotto-Peer"), "d75ae0")

        let body = try XCTUnwrap(request.httpBody)
        let json = try XCTUnwrap(JSONSerialization.jsonObject(with: body) as? [String: Any])
        XCTAssertEqual(json["tool_name"] as? String, "send_sms")
        XCTAssertEqual(json["scope"] as? String, "global")
        XCTAssertEqual(json["enabled"] as? Bool, true)
        // The route's body forbids extra keys, and an omitted optional is how it reads
        // "inherit the risk tier's default" and "stamp this at receipt".
        XCTAssertNil(json["confirm"])
        XCTAssertNil(json["updated_at"])
        XCTAssertEqual(Set(json.keys), ["tool_name", "scope", "enabled"])
    }

    func testSetToolPolicySendsAConfirmationOverrideWhenGiven() async throws {
        let transport = FakeHTTPTransport(responses: [
            .json(#"""
            {"tool_name":"send_sms","scope":"global","scope_id":null,"enabled":true,
            "confirm":"always","updated_at":1750000000.0}
            """#),
        ])

        let stored = try await makeClient(transport)
            .setToolPolicy(tool: "send_sms", enabled: true, confirm: .always)

        XCTAssertEqual(stored.confirm, "always")
        let recorded = await transport.requests()
        let request = try XCTUnwrap(recorded.first)
        let body = try XCTUnwrap(request.httpBody)
        let json = try XCTUnwrap(JSONSerialization.jsonObject(with: body) as? [String: Any])
        XCTAssertEqual(json["confirm"] as? String, "always")
    }

    func testAnUnknownToolSurfacesTheEnvelope() async throws {
        let transport = FakeHTTPTransport(responses: [
            .json(#"""
            {"error":{"message":"unknown tool: teleport","type":"invalid_request_error",
            "param":"tool_name","code":"unknown_tool"}}
            """#, status: 422),
        ])

        do {
            _ = try await makeClient(transport).setToolPolicy(tool: "teleport", enabled: true)
            XCTFail("expected the 422 to throw")
        } catch let OrchestratorError.api(status, message, _, param, code) {
            XCTAssertEqual(status, 422)
            XCTAssertEqual(message, "unknown tool: teleport")
            XCTAssertEqual(param, "tool_name")
            XCTAssertEqual(code, "unknown_tool")
        }
    }
}
