// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import Foundation
import OrchestratorClient
@testable import SottoWorkspace
import Testing

/// The packaged reference-baseline reader (`docs/plans/2026-08-13-sotto-eval.md` Phase
/// F6): reference reports staged into the bundle at build time (`package.sh`), read with
/// no orchestrator and no live model.
@Suite("Packaged baselines")
struct PackagedBaselinesTests {
    /// Writes one sample baseline JSON (the same shape `EvalModelsTests`/
    /// `OrchestratorEvalTests` decode) to a fresh temp directory and returns it.
    private func makeBaselineDirectory() throws -> URL {
        let directory = FileManager.default.temporaryDirectory
            .appendingPathComponent("PackagedBaselinesTests-\(UUID().uuidString)", isDirectory: true)
        try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
        let json = """
        {"suite_version":"v1","model_tag":"gemma4:26b-mlx","think_modes":["off"],\
        "host_label":"reference-host","generated_at":"2026-08-13T00:00:00Z","dimensions":[],\
        "latency_authoritative":false,"judge_model":null,\
        "verdict":{"code":"recommended","summary":"Recommended"},"notes":[],\
        "prompt_notes_used":true,"prompt_notes_sha256":"0f3a"}
        """
        try json.write(
            to: directory.appendingPathComponent("gemma4_26b-mlx.json"),
            atomically: true,
            encoding: .utf8
        )
        return directory
    }

    @Test("a baseline for a known tag decodes from the bundled reports")
    func knownTagDecodes() throws {
        let directory = try makeBaselineDirectory()
        defer { try? FileManager.default.removeItem(at: directory) }
        let baselines = PackagedBaselines(directoryURL: directory)

        let report = try #require(baselines.baseline(forTag: "gemma4:26b-mlx"))

        #expect(report.modelTag == "gemma4:26b-mlx")
        #expect(report.hostLabel == "reference-host")
        #expect(report.latencyAuthoritative == false)
        #expect(report.verdict?.code == "recommended")
    }

    @Test("an unknown tag has no baseline")
    func unknownTagReturnsNil() throws {
        let directory = try makeBaselineDirectory()
        defer { try? FileManager.default.removeItem(at: directory) }
        let baselines = PackagedBaselines(directoryURL: directory)

        #expect(baselines.baseline(forTag: "gemma4:31b-mlx") == nil)
    }

    @Test("an installed `:latest` tag finds a report filed under the bare name")
    func bareReportMatchesLatestTag() throws {
        let directory = FileManager.default.temporaryDirectory
            .appendingPathComponent("PackagedBaselinesTests-\(UUID().uuidString)", isDirectory: true)
        try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: directory) }
        let json = """
        {"suite_version":"v1","model_tag":"hf.co/org/model","think_modes":["off"],\
        "host_label":"reference-host","generated_at":"2026-08-13T00:00:00Z","dimensions":[],\
        "latency_authoritative":false,"judge_model":null,"verdict":null,"notes":[]}
        """
        try json.write(
            to: directory.appendingPathComponent("hf.co_org_model.json"),
            atomically: true,
            encoding: .utf8
        )
        let baselines = PackagedBaselines(directoryURL: directory)

        #expect(baselines.baseline(forTag: "hf.co/org/model:latest")?.modelTag == "hf.co/org/model")
        #expect(baselines.baseline(forTag: "hf.co/org/model")?.modelTag == "hf.co/org/model")
        #expect(baselines.baseline(forTag: "hf.co/org/model:Q4_K_M") == nil)
    }

    @Test("a registry port is not read as a tag")
    func registryPortIsUntagged() {
        #expect(PackagedBaselines.canonicalTag("localhost:5000/org/model") == "localhost:5000/org/model:latest")
        #expect(PackagedBaselines.canonicalTag("gemma4:26b-mlx") == "gemma4:26b-mlx")
    }

    @Test("a missing directory yields no baselines rather than crashing")
    func missingDirectoryIsEmpty() {
        let missing = FileManager.default.temporaryDirectory
            .appendingPathComponent("PackagedBaselinesTests-missing-\(UUID().uuidString)", isDirectory: true)
        let baselines = PackagedBaselines(directoryURL: missing)

        #expect(baselines.baseline(forTag: "gemma4:26b-mlx") == nil)
    }
}
