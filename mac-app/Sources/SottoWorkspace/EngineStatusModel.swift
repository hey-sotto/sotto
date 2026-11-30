// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import Foundation
import Supervisor

/// Holds how the model engine compares with the pinned version, for the Services pane.
///
/// The supervisor's monitor ticks every few seconds, so the engine is read only when the
/// answer could have changed: the first time, when the source switches between an adopted
/// outside instance and one Sotto launches, and whenever the engine goes from not running
/// to running (the only moment its version can change). A result that could not settle
/// anything (`absent`, `unknown`) is not kept: it is read again once `retryInterval` has
/// passed. An adopted engine that is not up yet is not asked at all. A read that finishes
/// after a newer one began is dropped.
@MainActor
public final class EngineStatusModel: ObservableObject {
    /// The latest comparison, or nil before the first read.
    @Published public private(set) var status: EngineStatus?

    private let check: @Sendable (EngineChecker.Source) async -> EngineStatus
    private let retryInterval: TimeInterval
    private let now: @Sendable () -> Date
    private var lastSource: EngineChecker.Source?
    private var wasUp = false
    private var lastRead: Date?
    private var generation = 0

    /// Creates a model.
    ///
    /// - Parameters:
    ///   - retryInterval: Seconds before an `absent` or `unknown` result is read again.
    ///   - now: The clock. Tests pass a fake.
    ///   - check: Reads the engine for one source. Production wraps an `EngineChecker`;
    ///     tests pass a fake.
    public init(
        retryInterval: TimeInterval = 60,
        now: @escaping @Sendable () -> Date = { Date() },
        check: @escaping @Sendable (EngineChecker.Source) async -> EngineStatus
    ) {
        self.retryInterval = retryInterval
        self.now = now
        self.check = check
    }

    /// Creates a model over a real checker.
    ///
    /// - Parameter checker: The checker to read the engine with.
    public convenience init(checker: EngineChecker) {
        self.init { await checker.check($0) }
    }

    /// Re-reads the engine from a supervisor snapshot.
    ///
    /// - Parameters:
    ///   - states: The state of each service.
    ///   - adopted: The services the supervisor adopted from outside.
    public func refresh(states: [ManagedService: ServiceState], adopted: Set<ManagedService>) async {
        await refresh(isExternal: adopted.contains(.ollama), isUp: states[.ollama] == .running)
    }

    /// Re-reads the engine when the situation changed since the last read.
    ///
    /// - Parameters:
    ///   - isExternal: Whether the supervisor adopted an outside instance.
    ///   - isUp: Whether the engine is running.
    public func refresh(isExternal: Bool, isUp: Bool) async {
        let source: EngineChecker.Source = isExternal ? .adopted : .launched
        let cameUp = isUp && !wasUp
        wasUp = isUp
        if source != lastSource {
            // A read still in flight belongs to the other source, so it must not land.
            generation += 1
        }
        if isExternal, !isUp {
            return
        }
        guard needsRead(source: source, cameUp: cameUp) else {
            return
        }
        lastSource = source
        lastRead = now()
        generation += 1
        let request = generation
        let result = await check(source)
        guard request == generation else {
            return
        }
        status = result
    }

    private func needsRead(source: EngineChecker.Source, cameUp: Bool) -> Bool {
        guard let lastRead, source == lastSource, !cameUp else {
            return true
        }
        switch status {
        case .none, .absent, .unknown:
            return now().timeIntervalSince(lastRead) >= retryInterval
        default:
            return false
        }
    }
}

extension EngineChecker.Source: Equatable {}
