// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import Foundation
@testable import OrchestratorClient
import XCTest

/// The streamed turn (`docs/specs/api.md` section 8): the five-step event sequence,
/// the usage-only chunk, the out-of-band capture artifact, and the three ways a turn
/// can fail (an HTTP failure, a mid-stream envelope, and a stream with no `[DONE]`).
final class OrchestratorStreamTests: XCTestCase {
    private func makeClient(_ transport: FakeHTTPTransport) -> OrchestratorClient {
        OrchestratorClient(
            endpoint: OrchestratorEndpoint(baseURL: URL(string: "http://127.0.0.1:8000")!),
            peer: StaticPeerIdentity("d75ae0"),
            transport: transport
        )
    }

    /// One SSE event: the `data:` line plus the blank line that dispatches it.
    private func event(_ payload: String) -> [String] {
        ["data: \(payload)", ""]
    }

    /// One `chat.completion.chunk` carrying a single choice.
    private func chunk(delta: String, finish: String = "null") -> [String] {
        let head = #"{"id":"c","object":"chat.completion.chunk","created":1,"model":"gemma4:26b-mlx","#
        let choices = #""choices":[{"index":0,"delta":\#(delta),"finish_reason":\#(finish)}]}"#
        return event(head + choices)
    }

    /// Collects every event a turn emits.
    private func drain(_ transport: FakeHTTPTransport) async throws -> [ChatStreamEvent] {
        let request = ChatCompletionRequest(model: "sotto", messages: [.user("hi")])
        var events: [ChatStreamEvent] = []
        for try await event in makeClient(transport).stream(request) {
            events.append(event)
        }
        return events
    }

    func testYieldsRoleThenDeltasThenFinish() async throws {
        let transport = FakeHTTPTransport(streams: [
            chunk(delta: #"{"role":"assistant"}"#)
                + chunk(delta: #"{"content":"Hello"}"#)
                + chunk(delta: #"{"content":" there"}"#)
                + chunk(delta: "{}", finish: #""stop""#)
                + event(OrchestratorConstants.doneSentinel),
        ])

        let events = try await drain(transport)

        // Every chunk names the model, and the served tag is reported once, first.
        XCTAssertEqual(events, [
            .served(model: "gemma4:26b-mlx"),
            .role("assistant"),
            .delta("Hello"),
            .delta(" there"),
            .finished(reason: "stop"),
        ])
    }

    func testTheServedModelComesFromTheFirstChunkThatNamesOne() async throws {
        let transport = FakeHTTPTransport(streams: [
            event(#"{"choices":[{"index":0,"delta":{"role":"assistant"},"finish_reason":null}]}"#)
                + chunk(delta: #"{"content":"hi"}"#)
                + event(
                    #"{"object":"chat.completion.chunk","model":"other:1b","#
                        + #""choices":[{"index":0,"delta":{},"finish_reason":"stop"}]}"#
                )
                + event(OrchestratorConstants.doneSentinel),
        ])

        let events = try await drain(transport)

        XCTAssertEqual(events, [
            .role("assistant"),
            .served(model: "gemma4:26b-mlx"),
            .delta("hi"),
            .finished(reason: "stop"),
        ])
    }

    func testTheRequestAsksForTheEventStream() async throws {
        let transport = FakeHTTPTransport(streams: [event(OrchestratorConstants.doneSentinel)])

        _ = try await drain(transport)

        let recorded = await transport.requests()
        let sent = try XCTUnwrap(recorded.first)
        XCTAssertEqual(sent.url?.path, "/v1/chat/completions")
        XCTAssertEqual(sent.value(forHTTPHeaderField: "Accept"), "text/event-stream")
        let body = try XCTUnwrap(sent.httpBody.flatMap { String(data: $0, encoding: .utf8) })
        XCTAssertTrue(body.contains(#""stream":true"#), "unexpected body: \(body)")
    }

    func testSurfacesTheUsageChunkAndTheCaptureArtifact() async throws {
        let usage = #"{"prompt_tokens":4,"completion_tokens":2,"total_tokens":6}"#
        let transport = FakeHTTPTransport(streams: [
            event(
                #"{"id":"c","object":"chat.completion.chunk","created":1,"#
                    + #""model":"gemma4:26b-mlx","choices":[],"usage":\#(usage)}"#
            )
                + event(#"{"object":"sotto.memory.proposals","proposals":[]}"#)
                + event(OrchestratorConstants.doneSentinel),
        ])

        let events = try await drain(transport)

        XCTAssertEqual(Array(events.prefix(2)), [
            .served(model: "gemma4:26b-mlx"),
            .usage(TokenUsage(promptTokens: 4, completionTokens: 2, totalTokens: 6)),
        ])
        guard case let .artifact(object, _) = events.last else {
            return XCTFail("expected a trailing artifact event, got \(String(describing: events.last))")
        }
        XCTAssertEqual(object, "sotto.memory.proposals")
    }

    func testMidStreamErrorEnvelopeThrows() async throws {
        let envelope = #"{"error":{"message":"backend down","type":"upstream_error","#
            + #""param":null,"code":"model_backend_unavailable"}}"#
        let transport = FakeHTTPTransport(streams: [event(envelope)])

        do {
            _ = try await drain(transport)
            XCTFail("expected the mid-stream error to throw")
        } catch let error as OrchestratorError {
            guard case let .api(_, message, _, _, code) = error else {
                return XCTFail("expected an api error, got \(error)")
            }
            XCTAssertEqual(message, "backend down")
            XCTAssertEqual(code, "model_backend_unavailable")
        }
    }

    func testAStreamThatEndsWithoutDoneIsAFailedTurn() async throws {
        let transport = FakeHTTPTransport(streams: [chunk(delta: #"{"content":"partial"}"#)])

        do {
            _ = try await drain(transport)
            XCTFail("expected a truncated stream to throw")
        } catch let error as OrchestratorError {
            guard case .truncatedStream = error else {
                return XCTFail("expected a truncatedStream error, got \(error)")
            }
        }
    }

    func testAFailureStatusIsMappedFromTheEnvelopeBody() async throws {
        let envelope = #"{"error":{"message":"bad model","type":"invalid_request_error","#
            + #""param":"model","code":"model_not_found"}}"#
        let transport = FakeHTTPTransport(streams: [[envelope]], streamStatus: 400)

        do {
            _ = try await drain(transport)
            XCTFail("expected the 400 to throw")
        } catch let error as OrchestratorError {
            XCTAssertEqual(
                error,
                .api(
                    status: 400,
                    message: "bad model",
                    type: "invalid_request_error",
                    param: "model",
                    code: "model_not_found"
                )
            )
        }
    }

    func testAbandoningTheStreamTearsTheHTTPReadDown() async throws {
        // The producer is paced, so the script is genuinely still being produced when
        // the consumer walks away: nothing here passes if the teardown is removed.
        let torn = expectation(description: "the transport stream terminated")
        let transport = FakeHTTPTransport(
            streams: [
                chunk(delta: #"{"content":"one"}"#)
                    + chunk(delta: #"{"content":"two"}"#)
                    + event(OrchestratorConstants.doneSentinel),
            ],
            paceStream: true,
            onStreamTerminated: { torn.fulfill() }
        )

        var seen: [ChatStreamEvent] = []
        let request = ChatCompletionRequest(model: "sotto", messages: [.user("hi")])
        for try await event in makeClient(transport).stream(request) {
            seen.append(event)
            if case .delta = event {
                break // the caller walked away after the first fragment.
            }
        }

        XCTAssertEqual(seen, [.served(model: "gemma4:26b-mlx"), .delta("one")])
        await fulfillment(of: [torn], timeout: 2)
    }

    func testTheEchoedRoutingIdsArriveFirst() async throws {
        let transport = FakeHTTPTransport(
            streams: [chunk(delta: #"{"content":"hi"}"#) + event(OrchestratorConstants.doneSentinel)],
            streamHeaders: [
                OrchestratorConstants.projectHeader: "p1",
                OrchestratorConstants.chatHeader: "c1",
            ]
        )

        let events = try await drain(transport)

        XCTAssertEqual(events.first, .routing(projectID: "p1", chatID: "c1"))
    }

    func testTheRoutingEventIsOmittedWhenNoIdWasEchoed() async throws {
        let transport = FakeHTTPTransport(
            streams: [chunk(delta: #"{"content":"hi"}"#) + event(OrchestratorConstants.doneSentinel)]
        )

        let events = try await drain(transport)

        XCTAssertEqual(events, [.served(model: "gemma4:26b-mlx"), .delta("hi")])
    }

    func testAnUnparsablePayloadIsIgnoredRatherThanFailingTheTurn() async throws {
        // api.md section 8.4: a client MUST ignore a data payload that is neither
        // valid chunk JSON nor [DONE]. Failing the turn over one would discard a
        // reply the server delivered correctly.
        let transport = FakeHTTPTransport(streams: [
            event("not json at all")
                + chunk(delta: #"{"content":"hi"}"#)
                + event(OrchestratorConstants.doneSentinel),
        ])

        let events = try await drain(transport)

        XCTAssertEqual(events, [.served(model: "gemma4:26b-mlx"), .delta("hi")])
    }

    func testAChunkWithoutTheObjectDiscriminatorStillDelivers() async throws {
        let transport = FakeHTTPTransport(streams: [
            event(#"{"choices":[{"index":0,"delta":{"content":"hi"},"finish_reason":"stop"}]}"#)
                + event(OrchestratorConstants.doneSentinel),
        ])

        let events = try await drain(transport)

        XCTAssertEqual(events, [.delta("hi"), .finished(reason: "stop")])
    }
}
