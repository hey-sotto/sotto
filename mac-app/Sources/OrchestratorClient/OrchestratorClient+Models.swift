// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import Foundation

/// The model-management surface (`docs/specs/api.md` section 6.1): which models are
/// installed on the mini, which single one is pinned active, which are resident, and
/// the download that adds another.
///
/// Split from the completion extension because it is a different contract with a
/// different shape: Sotto's own `{models, active, loaded}` listing rather than
/// OpenAI's model list, and a newline-delimited progress stream rather than SSE.
public extension OrchestratorClient {
    /// The media type the pull stream is delivered in (api.md section 6.1).
    private static var ndjsonMediaType: String {
        "application/x-ndjson"
    }

    /// Lists the installed models, the active pin, and the resident set.
    func models() async throws -> ModelCatalog {
        try await get(path: apiPath("/models"))
    }

    /// Pins one active model for every turn, or restores the fast/quality routing.
    ///
    /// The server pins the tag resident before it persists the choice, so a tag the
    /// backend rejects fails here and never becomes a broken active model. Passing
    /// nil clears the override without touching the backend.
    ///
    /// - Parameter model: The backend tag to pin, or nil to restore tier routing.
    /// - Returns: The active tag now in effect, or nil when routing is on.
    func setActiveModel(_ model: String?) async throws -> String? {
        let response: ActiveModelResponse = try await send(
            method: "POST",
            path: apiPath("/models/active"),
            body: ActiveModelBody(model: model)
        )
        return response.active
    }

    /// Downloads a model, yielding the backend's progress as it arrives.
    ///
    /// The stream finishes when the download ends. A backend failure arrives as a
    /// terminal `error` line rather than as a thrown error (api.md 6.1), so only a
    /// failure of the HTTP call itself throws. Abandoning the stream cancels the
    /// read, which stops a multi-gigabyte transfer nobody is watching.
    ///
    /// - Parameter model: The backend tag to download.
    /// - Returns: The download's progress lines.
    nonisolated func pullModel(_ model: String) -> AsyncThrowingStream<ModelPullProgress, Error> {
        AsyncThrowingStream { continuation in
            let task = Task {
                do {
                    try await self.runPull(model, into: continuation)
                    continuation.finish()
                } catch {
                    continuation.finish(throwing: error)
                }
            }
            continuation.onTermination = { _ in task.cancel() }
        }
    }

    /// Drives one download into `continuation`, throwing only on a failed HTTP call.
    private func runPull(
        _ model: String,
        into continuation: AsyncThrowingStream<ModelPullProgress, Error>.Continuation
    ) async throws {
        let request = try await makeRequest(
            method: "POST",
            path: apiPath("/models/pull"),
            body: ModelPullBody(model: model),
            accept: OrchestratorClient.ndjsonMediaType
        )
        let response = try await transport.stream(request)
        guard response.status == 200 else {
            throw try await OrchestratorError.fromResponse(
                status: response.status,
                body: collect(response.lines)
            )
        }
        for try await line in response.lines {
            // Blank lines are framing and an unparseable line is a backend the
            // client is older than: neither is worth failing a download over, and
            // the terminal line the surface keys on is still ahead.
            let trimmed = line.trimmingCharacters(in: .whitespaces)
            guard !trimmed.isEmpty,
                  let progress = try? decoder.decode(ModelPullProgress.self, from: Data(trimmed.utf8))
            else {
                continue
            }
            continuation.yield(progress)
        }
    }
}
