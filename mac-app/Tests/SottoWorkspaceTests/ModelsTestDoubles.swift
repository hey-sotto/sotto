// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import Foundation
import OrchestratorClient
@testable import SottoWorkspace

// Test doubles for the Models surface. Internal, like the Chats, Projects, and Memory
// doubles, so any file in this target can use them.

/// A scripted `ModelsService`: the whole model-management surface with no orchestrator
/// and no Ollama.
///
/// `@unchecked Sendable` with no lock, like the other workspace doubles: every call
/// comes from `ModelsModel`, which is main-actor isolated, and the tests that push pull
/// progress are main-actor too, so the accesses are serialized.
final class FakeModelsService: ModelsService, @unchecked Sendable {
    /// What the next `catalog()` answers. Later reads see whatever the test left here.
    var catalog = makeCatalog()
    /// Fails the next `catalog()` call.
    var catalogFailure: Error?
    /// Fails the next `setActive` call.
    var activeFailure: Error?
    /// Progress lines the pull emits before it parks or finishes.
    var pullScript: [ModelPullProgress] = []
    /// Fails the pull stream instead of running the script.
    var pullFailure: Error?
    /// When true the pull stays open after the script, so a test can emit more lines
    /// (or prove a second download is refused) while one is still running.
    var parksPull = false
    /// When true `catalog()` parks until `releaseCatalog()` is called, so a test can
    /// land a newer read while an older one is still in flight.
    var parksCatalog = false
    /// When true `setActive` parks until `releaseActive()` is called, so a test can
    /// act while a switch is still in flight.
    var parksActive = false
    /// Events the eval run emits before finishing.
    var evalScript: [EvalEvent] = []
    /// Fails the eval stream instead of running the script.
    var evalFailure: Error?
    /// When true the eval stream stays open after the script, so a test can prove
    /// cancellation or a refused second run while one is still in flight.
    var parksEval = false

    private(set) var catalogCalls = 0
    private(set) var activeRequests: [String] = []
    private(set) var pulled: [String] = []
    private(set) var pullTerminated = false
    private(set) var evaluated: [EvalRunRequest] = []
    private(set) var evalTerminated = false

    private var pullContinuation: AsyncThrowingStream<ModelPullProgress, Error>.Continuation?
    private var evalContinuation: AsyncThrowingStream<EvalEvent, Error>.Continuation?
    // The gate is sticky, like the Memories double's: a release that arrives before the
    // call has parked is remembered rather than lost. A caller suspends on the way into
    // an `async` seam, so "the task has started" does not mean "the fake has parked",
    // and a plain continuation handoff deadlocks whenever the release wins that race.
    private var catalogGate: CheckedContinuation<Void, Never>?
    private var catalogReleased = false
    private var activeGate: CheckedContinuation<Void, Never>?
    private var activeReleased = false

    func catalog() async throws -> ModelCatalog {
        catalogCalls += 1
        // Captured on the way in, so a parked read answers with the catalog as it was
        // when it started rather than with whatever a later test line left behind.
        let answer = catalog
        if parksCatalog, !catalogReleased {
            await withCheckedContinuation { catalogGate = $0 }
        }
        if let catalogFailure {
            throw catalogFailure
        }
        return answer
    }

    /// Lets a parked (or about to park) `setActive` call finish.
    func releaseActive() {
        activeReleased = true
        activeGate?.resume()
        activeGate = nil
    }

    /// Lets a parked (or about to park) `catalog()` call finish.
    func releaseCatalog() {
        catalogReleased = true
        catalogGate?.resume()
        catalogGate = nil
    }

    func setActive(_ model: String) async throws -> String {
        activeRequests.append(model)
        if parksActive, !activeReleased {
            await withCheckedContinuation { activeGate = $0 }
        }
        if let activeFailure {
            throw activeFailure
        }
        return model
    }

    func pull(_ model: String) -> AsyncThrowingStream<ModelPullProgress, Error> {
        pulled.append(model)
        if let pullFailure {
            return AsyncThrowingStream { $0.finish(throwing: pullFailure) }
        }
        let script = pullScript
        let parks = parksPull
        return AsyncThrowingStream { continuation in
            pullContinuation = continuation
            continuation.onTermination = { [weak self] _ in
                self?.pullTerminated = true
            }
            for progress in script {
                continuation.yield(progress)
            }
            if !parks {
                continuation.finish()
            }
        }
    }

    /// Pushes one more progress line into a parked pull.
    func emit(_ progress: ModelPullProgress) {
        pullContinuation?.yield(progress)
    }

    /// Ends a parked pull cleanly, as a stream that simply stopped.
    func finishPull() {
        pullContinuation?.finish()
    }

    func evaluate(_ request: EvalRunRequest) -> AsyncThrowingStream<EvalEvent, Error> {
        evaluated.append(request)
        if let evalFailure {
            return AsyncThrowingStream { $0.finish(throwing: evalFailure) }
        }
        let script = evalScript
        let parks = parksEval
        return AsyncThrowingStream { continuation in
            evalContinuation = continuation
            continuation.onTermination = { [weak self] _ in
                self?.evalTerminated = true
            }
            for event in script {
                continuation.yield(event)
            }
            if !parks {
                continuation.finish()
            }
        }
    }

    /// Pushes one more event into a parked eval run.
    func emitEval(_ event: EvalEvent) {
        evalContinuation?.yield(event)
    }

    /// Ends a parked eval run cleanly, as a stream that simply stopped.
    func finishEval() {
        evalContinuation?.finish()
    }
}

/// A failure a fake can be scripted with, distinct from `OrchestratorError` so a test
/// can tell "the seam failed" from "the contract failed".
enum FakeModelsFailure: Error, Equatable {
    case boom
}

/// The comparison page a scripted catalog points at.
let testEvaluationsURL = URL(string: "https://sotto.doyled-it.com/evaluations.html")!

/// Builds a catalog for a test. The server always names a model in use and a
/// recommended one, so the defaults do too.
func makeCatalog(
    _ models: [InstalledModel] = [],
    active: String = "gemma4:26b-mlx",
    recommended: String = "gemma4:26b-mlx",
    loaded: [ResidentModel] = []
) -> ModelCatalog {
    ModelCatalog(
        models: models,
        active: active,
        recommended: recommended,
        evaluationsURL: testEvaluationsURL,
        loaded: loaded
    )
}

/// Builds an installed-model value for a test or a preview.
func makeInstalledModel(
    _ name: String,
    size: Int64? = 17_200_000_000,
    modifiedAt: String? = "2026-04-02T10:00:00Z",
    evaluation: ModelEvaluation? = nil
) -> InstalledModel {
    InstalledModel(name: name, size: size, modifiedAt: modifiedAt, evaluation: evaluation)
}

/// Builds a resident-model value for a test or a preview.
func makeResidentModel(
    _ name: String,
    sizeVRAM: Int64? = 16_000_000_000,
    expiresAt: String? = "2099-01-01T00:00:00Z"
) -> ResidentModel {
    ResidentModel(name: name, sizeVRAM: sizeVRAM, expiresAt: expiresAt)
}

/// Yields the main actor until `condition` holds, or gives up after a bounded number
/// of turns.
///
/// A single `Task.yield()` is not enough to observe a download task consuming one
/// progress line: how many scheduling turns that takes is not part of the contract,
/// and pinning it to one makes the test flaky rather than strict. The bound keeps a
/// genuinely stuck expectation failing fast instead of hanging the gate.
@MainActor
func settle(until condition: () -> Bool) async {
    for _ in 0 ..< 200 {
        if condition() {
            return
        }
        await Task.yield()
    }
}
