// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import Foundation
import OrchestratorClient

/// The reference eval reports staged into the app bundle at build time
/// (`docs/plans/2026-08-13-sotto-eval.md` Phase F, `scripts/package.sh`).
///
/// Every model measured on Sotto's own reference host ships with its report, so a
/// fresh install can show its quality numbers with no orchestrator, no live model,
/// and no wait. Having a baseline says nothing about which model is recommended: that
/// comes only from the server's `recommended` (`ModelRow.isRecommended`). Every packaged report carries
/// `latencyAuthoritative == false`: the pass/fail dimensions are real, but the latency
/// figures came from a different machine and are not this Mac's own performance.
///
/// Reads no live state and holds no lock, so building the index once at init and
/// keeping it in memory is fine even though the surface (`ModelsModel`) is
/// `@MainActor`: nothing here does.
public struct PackagedBaselines: Sendable {
    /// The resources subdirectory `package.sh` stages baseline reports into
    /// (`Contents/Resources/<baselinesDirectoryName>`). Exposed as a constant, not a
    /// literal repeated at each call site, so the mac-app and `scripts/package.sh`
    /// cannot drift onto two different paths without a test catching it
    /// (`PackagingTests.testPackagedBaselinesReadsThePathPackageScriptStages`).
    public static let baselinesDirectoryName = "EvalBaselines"

    private let byTag: [String: EvalReport]

    /// Creates a reader over the packaged baselines.
    ///
    /// - Parameters:
    ///   - bundle: The bundle to read `Contents/Resources/EvalBaselines` from.
    ///     Defaults to `Bundle.main`, the running app; a test points this at a fixture
    ///     bundle instead of standing up a real `.app`.
    public init(bundle: Bundle = .main) {
        self.init(
            directoryURL: bundle.resourceURL?.appendingPathComponent(PackagedBaselines.baselinesDirectoryName)
        )
    }

    /// Creates a reader over an explicit baselines directory.
    ///
    /// The direct seam a unit test drives: pointing at a temp directory with one
    /// fixture file needs no bundle resource wiring at all.
    ///
    /// - Parameter directoryURL: The directory to read `*.json` reports from, or nil
    ///   when the host bundle has no resources directory (a SwiftPM test bundle, for
    ///   example), in which case this reader carries no baselines.
    public init(directoryURL: URL?) {
        byTag = PackagedBaselines.loadReports(from: directoryURL)
    }

    /// The packaged baseline for a model tag, or nil when this tag was not evaluated
    /// on the reference host.
    ///
    /// Tags match the way Ollama resolves them, as the orchestrator matches them, so an
    /// installed `org/model:latest` finds a report filed under `org/model`.
    public func baseline(forTag tag: String) -> EvalReport? {
        byTag[PackagedBaselines.canonicalTag(tag)]
    }

    /// Spells a tag the way Ollama lists it, mirroring the orchestrator's
    /// `canonical_tag`: an untagged name gains `:latest`. A `:` only separates a tag in
    /// the last `/`-separated segment, so a registry port such as
    /// `localhost:5000/org/model` is still untagged.
    static func canonicalTag(_ tag: String) -> String {
        let lastSegment = tag.split(separator: "/", omittingEmptySubsequences: false).last ?? Substring(tag)
        return lastSegment.contains(":") ? tag : tag + ":latest"
    }

    /// Decodes every `*.json` report under `directoryURL`, indexed by `modelTag`.
    ///
    /// A report that fails to decode (a stale schema, a truncated file) is skipped
    /// rather than failing the whole read: one bad fixture must not blank the badge
    /// for every other recommended model.
    private static func loadReports(from directoryURL: URL?) -> [String: EvalReport] {
        guard let directoryURL else {
            return [:]
        }
        let files: [URL]
        do {
            files = try FileManager.default.contentsOfDirectory(
                at: directoryURL,
                includingPropertiesForKeys: nil
            ).filter { $0.pathExtension.lowercased() == "json" }
        } catch {
            return [:]
        }
        let decoder = JSONDecoder()
        var byTag: [String: EvalReport] = [:]
        for file in files {
            guard
                let data = try? Data(contentsOf: file),
                let report = try? decoder.decode(EvalReport.self, from: data)
            else {
                continue
            }
            byTag[canonicalTag(report.modelTag)] = report
        }
        return byTag
    }
}
