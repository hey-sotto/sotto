// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import Foundation
import OrchestratorClient
@testable import SottoWorkspace

struct FakePickError: Error {}

/// A pick store in memory, recording every write so a test can prove "no write".
final class FakePickStore: ModelPickStore, @unchecked Sendable {
    var pick: String?
    var failure: Error?
    private(set) var saves: [String?] = []

    init(pick: String? = nil) {
        self.pick = pick
    }

    func current() -> String? {
        pick
    }

    func save(_ tag: String?) throws {
        if let failure {
            throw failure
        }
        saves.append(tag)
        pick = tag
    }
}

/// A pull that serves a script, then finishes or parks. It never touches a network.
final class FakePuller: EnginePulling, @unchecked Sendable {
    var script: [ModelPullProgress] = []
    var failure: Error?
    var parks = false
    private(set) var pulled: [String] = []
    private var pullWaiters: [CheckedContinuation<Void, Never>] = []
    private var continuation: AsyncThrowingStream<ModelPullProgress, Error>.Continuation?

    func pull(_ model: String) -> AsyncThrowingStream<ModelPullProgress, Error> {
        pulled.append(model)
        let waiters = pullWaiters
        pullWaiters = []
        waiters.forEach { $0.resume() }
        return AsyncThrowingStream { continuation in
            self.continuation = continuation
            for line in self.script {
                continuation.yield(line)
            }
            if let failure = self.failure {
                continuation.finish(throwing: failure)
            } else if !self.parks {
                continuation.finish()
            }
        }
    }

    /// Suspends until a pull has started, so a test acts on a download that is under way.
    func waitForPull() async {
        if !pulled.isEmpty {
            return
        }
        await withCheckedContinuation { pullWaiters.append($0) }
    }

    func emit(_ line: ModelPullProgress) {
        continuation?.yield(line)
    }
}

/// The engine's model list, scriptable and countable.
final class FakeEngineModels: @unchecked Sendable {
    var tags: [String]?
    private(set) var reads = 0

    init(_ tags: [String]?) {
        self.tags = tags
    }

    func list() async throws -> [String] {
        reads += 1
        guard let tags else {
            throw URLError(.cannotConnectToHost)
        }
        return tags
    }
}

/// An engine list whose reads wait until the test releases them, to order slow reads.
final class GatedEngineModels: @unchecked Sendable {
    private var waiting: [CheckedContinuation<[String], Error>] = []
    private(set) var reads = 0

    func list() async throws -> [String] {
        reads += 1
        return try await withCheckedThrowingContinuation { waiting.append($0) }
    }

    /// Answers the unanswered read at a position (0 is the oldest).
    func release(at index: Int, _ tags: [String]?) {
        guard waiting.indices.contains(index) else {
            return
        }
        let next = waiting.remove(at: index)
        if let tags {
            next.resume(returning: tags)
        } else {
            next.resume(throwing: URLError(.cannotConnectToHost))
        }
    }

    var pending: Int {
        waiting.count
    }
}
