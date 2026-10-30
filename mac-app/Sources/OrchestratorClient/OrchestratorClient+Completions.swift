// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import Foundation

/// The OpenAI-compatible completion surface (`docs/specs/api.md` sections 5 and 8):
/// one aggregated call and one streamed turn. Split from the actor's core so each
/// file stays one readable surface.
public extension OrchestratorClient {
    // MARK: - Completions

    /// Runs one turn and returns the aggregated reply (`docs/specs/api.md` 5.2).
    ///
    /// Use `stream(_:)` for anything a human watches; this exists for the callers
    /// that only want the finished text (a title generation, a background summary).
    func complete(_ request: ChatCompletionRequest) async throws -> ChatCompletion {
        try await send(
            method: "POST",
            path: apiPath("/chat/completions"),
            body: ChatCompletionRequestBody(request, stream: false)
        )
    }

    /// Runs one streamed turn (`docs/specs/api.md` section 8).
    ///
    /// The returned stream yields the turn's events in contract order and finishes
    /// on the `[DONE]` sentinel. It throws rather than finishing when the turn
    /// fails: an HTTP failure, a mid-stream error envelope, or a stream that ends
    /// without `[DONE]`, which is a failed turn and not a short reply (8.2).
    /// Abandoning the stream cancels the HTTP read, so a dropped view tears the
    /// backend turn down instead of holding the connection.
    ///
    /// - Parameter request: The turn to run.
    /// - Returns: The turn's events.
    nonisolated func stream(
        _ request: ChatCompletionRequest
    ) -> AsyncThrowingStream<ChatStreamEvent, Error> {
        AsyncThrowingStream { continuation in
            let task = Task {
                do {
                    try await self.runStream(request, into: continuation)
                    continuation.finish()
                } catch {
                    continuation.finish(throwing: error)
                }
            }
            continuation.onTermination = { _ in task.cancel() }
        }
    }

    /// Drives one streamed turn into `continuation`, throwing on any failed turn.
    private func runStream(
        _ request: ChatCompletionRequest,
        into continuation: AsyncThrowingStream<ChatStreamEvent, Error>.Continuation
    ) async throws {
        let urlRequest = try await makeRequest(
            method: "POST",
            path: apiPath("/chat/completions"),
            body: ChatCompletionRequestBody(request, stream: true),
            accept: "text/event-stream"
        )
        let response = try await transport.stream(urlRequest)
        guard response.status == 200 else {
            throw try await OrchestratorError.fromResponse(
                status: response.status,
                body: collect(response.lines)
            )
        }

        // The routing ids arrive in the headers, before the first event, and are the
        // streamed path's only copy of them (api.md 7.4). Emitting them first means
        // a caller can bind the turn to its chat even if the stream then fails.
        let projectID = response.header(OrchestratorConstants.projectHeader)
        let chatID = response.header(OrchestratorConstants.chatHeader)
        if projectID != nil || chatID != nil {
            continuation.yield(.routing(projectID: projectID, chatID: chatID))
        }

        var decoder = SSEDecoder()
        var sawDone = false
        var reportedModel = false
        for try await line in response.lines {
            for payload in decoder.consume(line) {
                if payload == OrchestratorConstants.doneSentinel {
                    sawDone = true
                    break
                }
                for event in try decodeStreamPayload(payload) where admit(event, reportedModel: &reportedModel) {
                    continuation.yield(event)
                }
            }
            if sawDone {
                break
            }
        }
        if !sawDone {
            for payload in decoder.finish() where payload == OrchestratorConstants.doneSentinel {
                sawDone = true
            }
        }
        guard sawDone else {
            throw OrchestratorError.truncatedStream
        }
    }

    /// Whether to pass an event on. Every chunk names the model, and the caller needs
    /// it once per turn, so only the first `served` event passes.
    private func admit(_ event: ChatStreamEvent, reportedModel: inout Bool) -> Bool {
        guard case .served = event else {
            return true
        }
        defer { reportedModel = true }
        return !reportedModel
    }

    /// Turns one SSE payload into the events it carries.
    ///
    /// A mid-stream error envelope throws (api.md section 9.2): the turn failed, and
    /// a caller that only saw the stream finish would render a truncated reply as a
    /// complete one. A payload that is neither valid chunk JSON nor `[DONE]` is
    /// ignored, which section 8.4 makes a client MUST, so a heartbeat or a future
    /// server-side addition cannot fail an otherwise correct turn. An object that
    /// does parse but is not a chunk is surfaced as an artifact rather than dropped.
    private func decodeStreamPayload(_ payload: String) throws -> [ChatStreamEvent] {
        let data = Data(payload.utf8)
        if let envelope = try? decoder.decode(ErrorEnvelope.self, from: data) {
            throw OrchestratorError.api(
                status: 200,
                message: envelope.error.message,
                type: envelope.error.type,
                param: envelope.error.param,
                code: envelope.error.code
            )
        }
        guard let chunk = try? decoder.decode(ChatCompletionChunk.self, from: data) else {
            return []
        }
        // A chunk is recognized by what it carries, not only by its discriminator, so
        // a chunk whose `object` a future server renames still delivers its content
        // instead of being reported as an opaque artifact.
        let isChunk = chunk.object == "chat.completion.chunk" || chunk.choices != nil
        guard isChunk else {
            guard let object = chunk.object else {
                return [] // no discriminator and no content: nothing to route.
            }
            return [.artifact(object: object, payload: data)]
        }

        var events: [ChatStreamEvent] = []
        if let model = chunk.model, !model.isEmpty {
            events.append(.served(model: model))
        }
        for choice in chunk.choices ?? [] {
            if let role = choice.delta?.role {
                events.append(.role(role))
            }
            if let content = choice.delta?.content, !content.isEmpty {
                events.append(.delta(content))
            }
            if let reason = choice.finishReason {
                events.append(.finished(reason: reason))
            }
        }
        if let usage = chunk.usage {
            events.append(.usage(usage))
        }
        return events
    }
}
