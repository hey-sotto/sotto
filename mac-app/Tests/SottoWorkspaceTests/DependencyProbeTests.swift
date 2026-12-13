// SPDX-License-Identifier: AGPL-3.0-only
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
        models: @escaping @Sendable () async throws -> [String] = { ["gemma4:26b"] },
        savedURL: String = "",
        searxng: SearxngProbing? = nil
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
            installedModels: models,
            savedSearxngURL: { savedURL },
            searxng: searxng
        )
        return (probe, directory)
    }

    @Test("a fully staged Mac reports every dependency satisfied")
    func everythingPresent() async throws {
        let (probe, directory) = try makeProbe(
            installed: ["ollama", "sotto-orchestrator", "sotto-sidecar"],
            savedURL: "http://fake-search.invalid:1"
        )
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

    @Test("no models pulled is reported, but never blocks: the next step downloads one")
    func noModelsInstalled() async throws {
        let (probe, directory) = try makeProbe(
            installed: ["ollama", "sotto-orchestrator", "sotto-sidecar"],
            models: { [] }
        )
        defer { try? FileManager.default.removeItem(at: directory) }

        let report = await probe.probe()

        #expect(report.check(.model)?.status == .missing)
        #expect(report.blocking.isEmpty)
        #expect(DependencyID.model.remedy == "Choose and download one in the next step.")
        #expect(!DependencyID.model.remedy.contains(":"))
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

@Suite("Dependency probe web search")
struct DependencyProbeWebSearchTests {
    private static let found = URL(string: "http://fake-search.invalid:1")!

    private func makeProbe(
        savedURL: String,
        searxng: SearxngProbing?
    ) -> NativeDependencyProbe {
        NativeDependencyProbe(
            locator: ExecutableLocator(trustedDirectories: []),
            installedModels: { ["fake-model:1b"] },
            savedSearxngURL: { savedURL },
            searxng: searxng
        )
    }

    @Test("a saved URL satisfies web search with no probe call")
    func savedURLSkipsTheProbe() async {
        let fake = FakeSearxngProbe(result: Self.found)
        let report = await makeProbe(savedURL: "  http://fake-search.invalid:2  ", searxng: fake).probe()

        let check = report.check(.webSearch)
        #expect(check?.status == .satisfied)
        #expect(check?.detail == "http://fake-search.invalid:2")
        #expect(fake.calls == 0)
    }

    @Test("an empty URL and a probe hit is satisfied, naming where it was found")
    func probeHit() async {
        let fake = FakeSearxngProbe(result: Self.found)
        let report = await makeProbe(savedURL: "", searxng: fake).probe()

        #expect(report.check(.webSearch)?.status == .satisfied)
        #expect(report.check(.webSearch)?.detail == "found at http://fake-search.invalid:1")
        #expect(fake.calls == 1)
    }

    @Test("an empty URL and no answer is missing")
    func probeMiss() async {
        let fake = FakeSearxngProbe(result: nil)
        let report = await makeProbe(savedURL: "   ", searxng: fake).probe()

        #expect(report.check(.webSearch)?.status == .missing)
        #expect(fake.calls == 1)
    }

    @Test("no probe seam and no URL is missing")
    func noSeam() async {
        let report = await makeProbe(savedURL: "", searxng: nil).probe()
        #expect(report.check(.webSearch)?.status == .missing)
    }

    @Test("web search is last, never blocks, and is ignored by isSatisfied")
    func neverBlocks() async {
        let report = await makeProbe(savedURL: "", searxng: nil).probe()

        #expect(DependencyID.allCases.last == .webSearch)
        #expect(report.check(.webSearch)?.status == .missing)
        #expect(!report.blocking.contains { $0.id == .webSearch })

        let others = DependencyID.allCases.filter { $0 != .webSearch }
        let ready = DependencyReport(checks: DependencyID.allCases.map {
            DependencyCheck(id: $0, status: others.contains($0) ? .satisfied : .missing, detail: "x")
        })
        #expect(ready.blocking.isEmpty)
        #expect(ready.isSatisfied)
    }

    @Test("a missing engine still blocks beside a missing web search")
    func engineStillBlocks() {
        let report = DependencyReport(checks: DependencyID.allCases.map {
            DependencyCheck(id: $0, status: $0 == .ollama || $0 == .webSearch ? .missing : .satisfied, detail: "x")
        })
        #expect(report.blocking.map(\.id) == [.ollama])
        #expect(!report.isSatisfied)
    }

    @Test("the copy is exact and points at the public setup steps, not a repo path")
    func copy() {
        #expect(DependencyID.webSearch.title == "Web search (optional)")
        #expect(DependencyID.webSearch.blurb == "Lets the model look things up online. Needs a SearXNG on this Mac.")
        let remedy = "Optional. Set up SearXNG with the steps at "
            + "https://github.com/hey-sotto/sotto/tree/main/deploy/searxng, then check again."
        #expect(DependencyID.webSearch.remedy == remedy)
        let stripped = remedy.replacingOccurrences(
            of: "https://github.com/hey-sotto/sotto/tree/main/deploy/searxng", with: ""
        )
        #expect(!stripped.contains("deploy/searxng"))
    }

    @Test("the spoken row reads the title, the status, what it is for and the remedy")
    func accessibility() {
        let missing = DependencyCheck(id: .webSearch, status: .missing, detail: "No SearXNG answered.")
        #expect(missing.accessibilitySummary.hasPrefix("Web search (optional), optional, not set up."))
        #expect(missing.accessibilitySummary.contains(DependencyID.webSearch.remedy))
        let ready = DependencyCheck(id: .webSearch, status: .satisfied, detail: "http://fake-search.invalid:1")
        #expect(ready.accessibilitySummary.contains("ready"))
        let engine = DependencyCheck(id: .ollama, status: .missing, detail: "gone")
        #expect(engine.accessibilitySummary.contains("missing"))
        for id in DependencyID.allCases {
            let spoken = DependencyCheck(id: id, status: .satisfied, detail: "ok").accessibilitySummary
            #expect(spoken.contains(id.blurb), "\(id) must read its blurb")
        }
    }
}

@Suite("Dependency probe engine status")
struct DependencyProbeEngineTests {
    private func makeProbe(
        engine: EngineStatus?,
        ollamaInstalled: Bool = true
    ) throws -> (probe: NativeDependencyProbe, directory: URL) {
        let directory = URL(fileURLWithPath: NSTemporaryDirectory())
            .appendingPathComponent("sotto-deps-\(UUID().uuidString)", isDirectory: true)
        try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
        var names = ["sotto-orchestrator", "sotto-sidecar"]
        if ollamaInstalled {
            names.append("ollama")
        }
        for name in names {
            let path = directory.appendingPathComponent(name)
            try Data().write(to: path)
            try FileManager.default.setAttributes([.posixPermissions: 0o755], ofItemAtPath: path.path)
        }
        let probe = NativeDependencyProbe(
            locator: ExecutableLocator(trustedDirectories: [directory]),
            installedModels: { ["gemma4:26b"] },
            engineStatus: engine.map { status in { status } }
        )
        return (probe, directory)
    }

    @Test("the engine row carries the comparison with the pin")
    func carriesStatus() async throws {
        let differs = EngineStatus.differs(
            running: EngineVersion(text: "9.9.0"), pinned: EngineVersion(text: "9.9.9")
        )
        let (probe, directory) = try makeProbe(engine: differs)
        defer { try? FileManager.default.removeItem(at: directory) }

        let report = await probe.probe()

        #expect(report.check(.ollama)?.engine == differs)
        #expect(report.check(.ollama)?.status == .satisfied)
        #expect(report.check(.orchestrator)?.engine == nil)
    }

    @Test("a mismatch never blocks Continue")
    func mismatchDoesNotBlock() async throws {
        let differs = EngineStatus.differs(
            running: EngineVersion(text: "9.9.0"), pinned: EngineVersion(text: "9.9.9")
        )
        let (probe, directory) = try makeProbe(engine: differs)
        defer { try? FileManager.default.removeItem(at: directory) }

        #expect(await probe.probe().blocking.isEmpty)
    }

    @Test("a missing binary still blocks, and the row carries the pinned guide")
    func absentKeepsBlocking() async throws {
        let absent = EngineStatus.absent(pinned: EngineVersion(text: "9.9.9"))
        let (probe, directory) = try makeProbe(engine: absent, ollamaInstalled: false)
        defer { try? FileManager.default.removeItem(at: directory) }

        let report = await probe.probe()

        #expect(report.blocking.map(\.id) == [.ollama])
        #expect(report.check(.ollama)?.engine?.guide?.label == "Get Ollama 9.9.9")
    }

    @Test("with no engine reader the row carries no status")
    func noReader() async throws {
        let (probe, directory) = try makeProbe(engine: nil)
        defer { try? FileManager.default.removeItem(at: directory) }
        #expect(await probe.probe().check(.ollama)?.engine == nil)
    }
}
