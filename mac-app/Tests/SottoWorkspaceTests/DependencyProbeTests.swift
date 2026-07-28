// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import Foundation
@testable import SottoWorkspace
import Supervisor
import Testing

@Suite("Dependency detection")
struct DependencyProbeTests {
    /// A probe over a temporary trusted directory, so "installed" means a real file.
    private func makeProbe(
        installed: [String],
        models: @escaping @Sendable () async throws -> [String] = { ["gemma4:26b"] }
    ) throws -> (probe: NativeDependencyProbe, directory: URL) {
        let directory = URL(fileURLWithPath: NSTemporaryDirectory())
            .appendingPathComponent("sotto-deps-\(UUID().uuidString)", isDirectory: true)
        try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
        for name in installed {
            let path = directory.appendingPathComponent(name)
            try Data().write(to: path)
            try FileManager.default.setAttributes([.posixPermissions: 0o755], ofItemAtPath: path.path)
        }
        let probe = NativeDependencyProbe(
            locator: ExecutableLocator(trustedDirectories: [directory]),
            installedModels: models
        )
        return (probe, directory)
    }

    @Test("a fully staged Mac reports every dependency satisfied")
    func everythingPresent() async throws {
        let (probe, directory) = try makeProbe(installed: ["ollama", "sotto-orchestrator", "sotto-sidecar"])
        defer { try? FileManager.default.removeItem(at: directory) }

        let report = await probe.probe()

        #expect(report.checks.map(\.id) == DependencyID.allCases)
        #expect(report.checks.allSatisfy { $0.status == .satisfied })
        #expect(report.isSatisfied)
        #expect(report.blocking.isEmpty)
    }

    @Test("a missing model engine is blocking, and says how to fix it")
    func ollamaMissing() async throws {
        let (probe, directory) = try makeProbe(installed: ["sotto-orchestrator", "sotto-sidecar"])
        defer { try? FileManager.default.removeItem(at: directory) }

        let report = await probe.probe()

        let ollama = report.check(.ollama)
        #expect(ollama?.status == .missing)
        #expect(report.blocking.map(\.id) == [.ollama])
        #expect(!report.isSatisfied)
        #expect(ollama?.remedy.isEmpty == false)
    }

    @Test("the unbundled service binaries are reported one by one")
    func serviceBinariesMissing() async throws {
        // What a `.dmg` built today actually looks like: the app bundles no service
        // binaries yet (#244), so onboarding has to name each one rather than saying
        // "something is wrong".
        let (probe, directory) = try makeProbe(installed: ["ollama"])
        defer { try? FileManager.default.removeItem(at: directory) }

        let report = await probe.probe()

        #expect(report.check(.orchestrator)?.status == .missing)
        #expect(report.check(.sidecar)?.status == .missing)
        #expect(Set(report.blocking.map(\.id)) == [.orchestrator, .sidecar])
    }

    @Test("a resolved dependency reports where it was found")
    func satisfiedChecksCarryTheirPath() async throws {
        let (probe, directory) = try makeProbe(installed: ["ollama", "sotto-orchestrator", "sotto-sidecar"])
        defer { try? FileManager.default.removeItem(at: directory) }

        let report = await probe.probe()

        #expect(report.check(.ollama)?.detail.contains(directory.path) == true)
    }

    @Test("no models pulled is a blocking check, not a green one")
    func noModelsInstalled() async throws {
        let (probe, directory) = try makeProbe(
            installed: ["ollama", "sotto-orchestrator", "sotto-sidecar"],
            models: { [] }
        )
        defer { try? FileManager.default.removeItem(at: directory) }

        let report = await probe.probe()

        #expect(report.check(.model)?.status == .missing)
        #expect(report.blocking.map(\.id) == [.model])
    }

    @Test("an unreachable model engine leaves the model check unknown rather than green")
    func modelsUnreachable() async throws {
        let (probe, directory) = try makeProbe(
            installed: ["ollama", "sotto-orchestrator", "sotto-sidecar"],
            models: { throw URLError(.cannotConnectToHost) }
        )
        defer { try? FileManager.default.removeItem(at: directory) }

        let report = await probe.probe()

        // Ollama is installed but not serving yet, which is the normal state before the
        // supervisor starts it. Claiming a model is present would be a lie; claiming one
        // is missing would send the operator off to pull a model they may already have.
        let model = report.check(.model)
        #expect(model?.status == .unknown)
        #expect(model?.detail.isEmpty == false)
        #expect(report.blocking.isEmpty)
        #expect(!report.isSatisfied)
    }

    @Test("every dependency has a title and a remedy worth showing")
    func everyDependencyIsDescribed() {
        for id in DependencyID.allCases {
            #expect(!id.title.isEmpty)
            #expect(!id.remedy.isEmpty)
            #expect(!id.systemImage.isEmpty)
        }
    }
}
