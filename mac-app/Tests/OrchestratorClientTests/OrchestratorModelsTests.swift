// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import Foundation
@testable import OrchestratorClient
import XCTest

/// The model-management half of the data-plane client (`docs/specs/api.md` section
/// 6.1): the Sotto `{models, active, recommended, evaluations_url, loaded}` listing,
/// the model in use, and the newline-delimited download stream.
final class OrchestratorModelsTests: XCTestCase {
    private func makeClient(_ transport: FakeHTTPTransport) -> OrchestratorClient {
        OrchestratorClient(
            endpoint: OrchestratorEndpoint(baseURL: URL(string: "http://127.0.0.1:8000")!),
            peer: StaticPeerIdentity("d75ae0"),
            transport: transport
        )
    }

    func testCatalogDecodesRecommendedURLAndEvaluations() async throws {
        let transport = FakeHTTPTransport(responses: [.json(#"""
        {"models":[{"name":"gemma4:26b-mlx","size":17200000000,"modified_at":"2026-04-02T10:00:00Z",
                    "evaluation":{"verdict":"recommended","summary":"Recommended"}},
                   {"name":"gemma4:31b","size":null,"modified_at":null,"evaluation":null}],
         "active":"gemma4:26b-mlx",
         "recommended":"gemma4:26b-mlx",
         "evaluations_url":"https://sotto.doyled-it.com/evaluations.html",
         "loaded":[{"name":"gemma4:26b-mlx","size_vram":16000000000,"expires_at":"2099-01-01T00:00:00Z"}]}
        """#)])

        let catalog = try await makeClient(transport).models()

        XCTAssertEqual(catalog.models.map(\.name), ["gemma4:26b-mlx", "gemma4:31b"])
        XCTAssertEqual(catalog.models.first?.size, 17_200_000_000)
        XCTAssertEqual(catalog.models.first?.modifiedAt, "2026-04-02T10:00:00Z")
        XCTAssertEqual(
            catalog.models.first?.evaluation,
            ModelEvaluation(verdict: "recommended", summary: "Recommended")
        )
        // The backend omits both fields for some entries, and a model nobody has
        // evaluated carries a null verdict. Neither may fail the whole listing.
        XCTAssertNil(catalog.models.last?.size)
        XCTAssertNil(catalog.models.last?.modifiedAt)
        XCTAssertNil(catalog.models.last?.evaluation)
        XCTAssertEqual(catalog.active, "gemma4:26b-mlx")
        XCTAssertEqual(catalog.recommended, "gemma4:26b-mlx")
        XCTAssertEqual(catalog.evaluationsURL, URL(string: "https://sotto.doyled-it.com/evaluations.html"))
        XCTAssertEqual(catalog.loaded.first?.sizeVRAM, 16_000_000_000)
        XCTAssertEqual(catalog.loaded.first?.expiresAt, "2099-01-01T00:00:00Z")
        let recorded = await transport.requests()
        let request = try XCTUnwrap(recorded.first)
        XCTAssertEqual(request.httpMethod, "GET")
        XCTAssertEqual(request.url?.path, "/v1/models")
    }

    func testAnEvaluationIsOptionalOnTheWire() async throws {
        let transport = FakeHTTPTransport(responses: [.json(#"""
        {"models":[{"name":"gemma4:31b"}],"active":"gemma4:31b","recommended":"gemma4:26b-mlx",
         "evaluations_url":"https://sotto.doyled-it.com/evaluations.html","loaded":[]}
        """#)])

        let catalog = try await makeClient(transport).models()

        XCTAssertNil(catalog.models.first?.evaluation)
    }

    func testSetActiveSendsATagAndReadsTheTagBack() async throws {
        let transport = FakeHTTPTransport(responses: [.json(#"{"active":"gemma4:31b-mlx"}"#)])

        let active = try await makeClient(transport).setActiveModel("gemma4:31b-mlx")

        XCTAssertEqual(active, "gemma4:31b-mlx")
        let recorded = await transport.requests()
        let request = try XCTUnwrap(recorded.first)
        XCTAssertEqual(request.httpMethod, "POST")
        XCTAssertEqual(request.url?.path, "/v1/models/active")
        let body = try XCTUnwrap(request.httpBody.flatMap { String(data: $0, encoding: .utf8) })
        XCTAssertEqual(body, #"{"model":"gemma4:31b-mlx"}"#)
    }

    func testAnUnknownTagSurfacesModelNotFound() async throws {
        let transport = FakeHTTPTransport(responses: [
            .json(
                #"{"error":{"message":"backend rejected pin of 'nope'","type":"not_found","#
                    + #""param":null,"code":"model_not_found"}}"#,
                status: 404
            ),
        ])

        do {
            _ = try await makeClient(transport).setActiveModel("nope")
            XCTFail("expected the 404 to throw")
        } catch let OrchestratorError.api(status, _, _, _, code) {
            XCTAssertEqual(status, 404)
            XCTAssertEqual(code, "model_not_found")
        }
    }

    func testPullYieldsOneProgressValuePerLine() async throws {
        let transport = FakeHTTPTransport(streams: [[
            #"{"status":"pulling manifest"}"#,
            "",
            #"{"status":"pulling 8eeb52dfb3bb","total":1000,"completed":250}"#,
            #"{"status":"success"}"#,
        ]])

        var seen: [ModelPullProgress] = []
        for try await progress in makeClient(transport).pullModel("gemma4:26b") {
            seen.append(progress)
        }

        // The blank line is framing, not an event: draining it as one would put an
        // undecodable row in front of the human.
        XCTAssertEqual(seen.map(\.status), ["pulling manifest", "pulling 8eeb52dfb3bb", "success"])
        XCTAssertEqual(seen[1].total, 1000)
        XCTAssertEqual(seen[1].completed, 250)
        XCTAssertEqual(seen[1].fraction, 0.25)
        XCTAssertTrue(seen[2].isComplete)
        let recorded = await transport.requests()
        let request = try XCTUnwrap(recorded.first)
        XCTAssertEqual(request.httpMethod, "POST")
        XCTAssertEqual(request.url?.path, "/v1/models/pull")
        XCTAssertEqual(request.value(forHTTPHeaderField: "Accept"), "application/x-ndjson")
        let body = try XCTUnwrap(request.httpBody.flatMap { String(data: $0, encoding: .utf8) })
        XCTAssertTrue(body.contains(#""model":"gemma4:26b""#), "unexpected body: \(body)")
    }

    func testAFailedPullArrivesAsATerminalLineRatherThanAThrow() async throws {
        let transport = FakeHTTPTransport(streams: [[
            #"{"status":"pulling manifest"}"#,
            #"{"status":"error","error":"backend rejected pull of 'nope' (HTTP 404)"}"#,
        ]])

        var seen: [ModelPullProgress] = []
        for try await progress in makeClient(transport).pullModel("nope") {
            seen.append(progress)
        }

        // api.md 6.1: a backend failure is a terminal line, not an HTTP error, so a
        // client draining the stream always sees a clean end.
        XCTAssertEqual(seen.count, 2)
        XCTAssertTrue(seen[1].isFailure)
        XCTAssertEqual(seen[1].error, "backend rejected pull of 'nope' (HTTP 404)")
        XCTAssertFalse(seen[1].isComplete)
    }

    func testABareErrorLineIsAFailureEvenWithNoStatus() async throws {
        let transport = FakeHTTPTransport(streams: [[
            #"{"status":"pulling manifest"}"#,
            #"{"error":"pull model manifest: file does not exist"}"#,
        ]])

        var seen: [ModelPullProgress] = []
        for try await progress in makeClient(transport).pullModel("nope") {
            seen.append(progress)
        }

        // The orchestrator forwards the backend's own objects verbatim, and Ollama
        // reports a mid-stream failure as a bare `error` with no `status`. Requiring
        // the status would drop the one line that says what went wrong.
        XCTAssertEqual(seen.count, 2)
        XCTAssertTrue(seen[1].isFailure)
        XCTAssertEqual(seen[1].error, "pull model manifest: file does not exist")
    }

    func testAProgressLineWithNoTotalHasNoFraction() async throws {
        let transport = FakeHTTPTransport(streams: [[
            #"{"status":"verifying sha256 digest"}"#,
            #"{"status":"pulling 8eeb52dfb3bb","total":0,"completed":0}"#,
        ]])

        var seen: [ModelPullProgress] = []
        for try await progress in makeClient(transport).pullModel("gemma4:26b") {
            seen.append(progress)
        }

        // A missing or zero total is "no measurable progress yet", not 0%: dividing
        // by it would render a bar that means nothing (or crash the layout on NaN).
        XCTAssertNil(seen[0].fraction)
        XCTAssertNil(seen[1].fraction)
    }

    func testAnUndecodableLineIsIgnoredRatherThanFailingThePull() async throws {
        let transport = FakeHTTPTransport(streams: [[
            "not json at all",
            #"{"status":"success"}"#,
        ]])

        var seen: [ModelPullProgress] = []
        for try await progress in makeClient(transport).pullModel("gemma4:26b") {
            seen.append(progress)
        }

        XCTAssertEqual(seen.map(\.status), ["success"])
    }

    func testAnHTTPFailureOnThePullThrowsTheEnvelope() async throws {
        let envelope = #"{"error":{"message":"peer not trusted","type":"not_found","#
            + #""param":null,"code":"not_found"}}"#
        let transport = FakeHTTPTransport(streams: [[envelope]], streamStatus: 403)

        do {
            for try await _ in makeClient(transport).pullModel("gemma4:26b") {
                XCTFail("expected the 403 to throw before any progress")
            }
            XCTFail("expected the 403 to throw")
        } catch let OrchestratorError.api(status, message, _, _, _) {
            XCTAssertEqual(status, 403)
            XCTAssertEqual(message, "peer not trusted")
        }
    }

    func testAbandoningAPullTearsDownTheHTTPRead() async throws {
        let torndown = TearDownFlag()
        let transport = FakeHTTPTransport(
            streams: [[#"{"status":"pulling manifest"}"#, #"{"status":"success"}"#]],
            paceStream: true,
            onStreamTerminated: { torndown.mark() }
        )

        // Walking away after the first line must cancel the HTTP read rather than
        // leave a multi-gigabyte download streaming into nothing.
        for try await _ in makeClient(transport).pullModel("gemma4:26b") {
            break
        }
        for _ in 0 ..< 50 where !torndown.isMarked {
            await Task.yield()
        }

        XCTAssertTrue(torndown.isMarked)
    }
}

/// A one-way flag a scripted stream's teardown callback can set from any thread.
private final class TearDownFlag: @unchecked Sendable {
    private let lock = NSLock()
    private var marked = false

    func mark() {
        lock.lock()
        marked = true
        lock.unlock()
    }

    var isMarked: Bool {
        lock.lock()
        defer { lock.unlock() }
        return marked
    }
}
