// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import Foundation
import OrchestratorClient

/// Everything the Models surface needs from the orchestrator's management plane.
///
/// A protocol rather than the client itself so `ModelsModel` is driven by an in-memory
/// double in the unit gate: listing, pinning, and a whole download with its progress
/// are all exercised with no orchestrator, no Ollama, and no network.
public protocol ModelsService: Sendable {
    /// The installed models with their verdicts, the model in use, the recommended
    /// one, and the resident set (api.md 6.1).
    func catalog() async throws -> ModelCatalog

    /// Picks the one model every turn runs on and returns the tag now in use
    /// (api.md 6.1).
    func setActive(_ model: String) async throws -> String

    /// Downloads a model, yielding progress as it arrives (api.md 6.1).
    ///
    /// Not `async throws` on the way in, like the client call it wraps: the failure a
    /// download has is delivered inside the stream, so the caller has one place to
    /// watch rather than two.
    func pull(_ model: String) -> AsyncThrowingStream<ModelPullProgress, Error>

    /// Runs the eval suite against a model, yielding progress and finishing with the
    /// report (`docs/plans/2026-08-13-sotto-eval.md` Phase F).
    ///
    /// Not `async throws` on the way in, for the same reason as `pull`: the run's
    /// failure (or its report) arrives inside the stream.
    func evaluate(_ request: EvalRunRequest) -> AsyncThrowingStream<EvalEvent, Error>
}

/// `ModelsService` over the live data-plane client.
///
/// Nothing to drain or page: the management listing is a single flat object by
/// contract (api.md 6.1), so this is a thin forward rather than a second contract.
public struct OrchestratorModelsService: ModelsService {
    private let client: OrchestratorClient

    /// Creates the adapter over a data-plane client.
    public init(client: OrchestratorClient) {
        self.client = client
    }

    public func catalog() async throws -> ModelCatalog {
        try await client.models()
    }

    public func setActive(_ model: String) async throws -> String {
        try await client.setActiveModel(model)
    }

    public func pull(_ model: String) -> AsyncThrowingStream<ModelPullProgress, Error> {
        client.pullModel(model)
    }

    public func evaluate(_ request: EvalRunRequest) -> AsyncThrowingStream<EvalEvent, Error> {
        client.evaluate(request)
    }
}
