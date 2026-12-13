// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

import Foundation
import OrchestratorClient
@testable import SottoWorkspace
import Supervisor

// Test doubles for the Settings and onboarding surfaces. Internal, like the Chats,
// Projects, Memory, and Models doubles, so any file in this target can use them.

enum FakeSettingsError: Error {
    case denied
}

/// An in-memory `SettingsStore`, so the whole surface runs with no user defaults.
final class FakeSettingsStore: SettingsStore, @unchecked Sendable {
    private var settings: SottoSettings

    private(set) var saved: SottoSettings?

    init(settings: SottoSettings = SottoSettings()) {
        self.settings = settings
    }

    func load() -> SottoSettings {
        settings
    }

    func save(_ settings: SottoSettings) {
        self.settings = settings
        saved = settings
    }
}

/// Records what a save asked the app and the supervisor to do.
final class FakeSettingsApplier: SettingsApplier, @unchecked Sendable {
    private(set) var configurations: [ServiceConfiguration] = []
    private(set) var loginItemCalls: [Bool] = []
    var loginItemFailure: Error?

    func apply(_ configuration: ServiceConfiguration) async {
        configurations.append(configuration)
    }

    func setLoginItem(enabled: Bool) async throws {
        loginItemCalls.append(enabled)
        if let loginItemFailure {
            throw loginItemFailure
        }
    }
}

/// A scripted `ToolPolicyService`: the catalog read, the policy read, and the
/// write-through with no orchestrator. A successful write updates `policy`, the way the
/// canonical store would, so a re-read after a write sees it.
final class FakeToolPolicyService: ToolPolicyService, @unchecked Sendable {
    var catalog: [ToolCatalogEntry] = []
    var policy: [ToolPolicyEntry] = []
    var catalogFailure: Error?
    var policyFailure: Error?
    var writeFailure: Error?

    private(set) var writes: [(tool: String, enabled: Bool)] = []
    private(set) var catalogReads = 0

    func catalog() async throws -> [ToolCatalogEntry] {
        catalogReads += 1
        if let catalogFailure {
            throw catalogFailure
        }
        return catalog
    }

    func policy() async throws -> [ToolPolicyEntry] {
        if let policyFailure {
            throw policyFailure
        }
        return policy
    }

    func setEnabled(_ enabled: Bool, tool: String) async throws {
        if let writeFailure {
            throw writeFailure
        }
        writes.append((tool: tool, enabled: enabled))
        if let index = policy.firstIndex(where: { $0.name == tool }) {
            let current = policy[index]
            policy[index] = ToolPolicyEntry(
                name: current.name,
                executor: current.executor,
                row: .init(enabled: enabled, confirm: current.row?.confirm),
                effective: enabled
            )
        }
    }
}

/// A scripted dependency probe: a whole first run with no Ollama and no bundle.
final class FakeDependencyProbe: DependencyProbing, @unchecked Sendable {
    /// What the next probe answers. Later probes see whatever the test left here.
    var report: DependencyReport
    private(set) var calls = 0

    init(report: DependencyReport) {
        self.report = report
    }

    func probe() async -> DependencyReport {
        calls += 1
        return report
    }
}

/// An in-memory record of whether this Mac has been through onboarding.
final class FakeOnboardingStore: OnboardingStateStore, @unchecked Sendable {
    private(set) var completed: Bool

    init(completed: Bool = false) {
        self.completed = completed
    }

    func hasCompletedOnboarding() -> Bool {
        completed
    }

    func setCompletedOnboarding(_ value: Bool) {
        completed = value
    }
}

/// Builds a catalog entry without a round trip.
func makeToolEntry(
    _ name: String,
    risk: ToolRisk = .high,
    unavailableReason: String? = nil
) -> ToolCatalogEntry {
    ToolCatalogEntry(
        name: name,
        displayName: name.replacingOccurrences(of: "_", with: " ").capitalized,
        description: "The \(name) tool.",
        risk: risk,
        executor: "phone",
        backedBy: "android.permission.SEND_SMS",
        capability: name,
        unavailableReason: unavailableReason
    )
}

/// Builds a policy entry without a round trip. `row` nil means the scope states nothing.
func makePolicyEntry(
    _ name: String,
    executor: String = "phone",
    row: Bool? = nil,
    effective: Bool
) -> ToolPolicyEntry {
    ToolPolicyEntry(
        name: name,
        executor: executor,
        row: row.map { .init(enabled: $0) },
        effective: effective
    )
}

/// A scripted `SearxngProbing`: a call counter, a settable answer, and a hook that runs
/// while the probe is "in flight", so a test can race another call or a save against it.
final class FakeSearxngProbe: SearxngProbing, @unchecked Sendable {
    var result: URL?
    var onDetect: (@MainActor @Sendable () async -> Void)?
    private(set) var calls = 0

    init(result: URL? = nil) {
        self.result = result
    }

    func detect() async -> URL? {
        calls += 1
        await onDetect?()
        return result
    }
}

/// Holds a probe "in flight" until the test releases it, and counts how often it was entered.
@MainActor
final class ProbeGate {
    private(set) var entered = 0
    private var continuation: CheckedContinuation<Void, Never>?
    private var released = false

    /// Called by the probe: suspends until `release()`.
    func hold() async {
        entered += 1
        if released {
            return
        }
        await withCheckedContinuation { continuation = $0 }
    }

    func release() {
        released = true
        continuation?.resume()
        continuation = nil
    }
}

/// Polls `condition` on the main actor until it holds, failing the wait after ten seconds.
@MainActor
func waitUntil(_ condition: @MainActor () -> Bool) async -> Bool {
    let deadline = ContinuousClock.now + .seconds(10)
    while !condition() {
        if ContinuousClock.now > deadline {
            return false
        }
        await Task.yield()
    }
    return true
}
