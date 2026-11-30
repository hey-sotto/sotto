// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import Foundation
import Supervisor

/// Holds how the model engine compares with the pinned version, for the Services pane.
///
/// The supervisor's monitor ticks every few seconds, so the engine is read only when the
/// answer could have changed: the first time, and whenever the engine switches between
/// an adopted outside instance and one Sotto launches. An adopted engine that is not up
/// yet is not asked at all, because an unreachable engine would read as `unknown` and
/// then be remembered as such.
@MainActor
public final class EngineStatusModel: ObservableObject {
    /// The latest comparison, or nil before the first read.
    @Published public private(set) var status: EngineStatus?

    private let check: @Sendable (EngineChecker.Source) async -> EngineStatus
    private var lastSource: EngineChecker.Source?

    /// Creates a model.
    ///
    /// - Parameter check: Reads the engine for one source. Production wraps an
    ///   `EngineChecker`; tests pass a fake.
    public init(check: @escaping @Sendable (EngineChecker.Source) async -> EngineStatus) {
        self.check = check
    }

    /// Creates a model over a real checker.
    ///
    /// - Parameter checker: The checker to read the engine with.
    public convenience init(checker: EngineChecker) {
        self.init { await checker.check($0) }
    }

    /// Re-reads the engine when the situation changed since the last read.
    ///
    /// - Parameters:
    ///   - isExternal: Whether the supervisor adopted an outside instance.
    ///   - isUp: Whether the engine is running.
    public func refresh(isExternal: Bool, isUp: Bool) async {
        let source: EngineChecker.Source = isExternal ? .adopted : .launched
        if isExternal, !isUp {
            return
        }
        guard source != lastSource else {
            return
        }
        lastSource = source
        status = await check(source)
    }
}

extension EngineChecker.Source: Equatable {}
