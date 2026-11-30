// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import Foundation

/// How the orchestrator spells a model tag: an untagged name gains `:latest`, the way Ollama
/// resolves it. A `:` only separates a tag in the last `/` segment, so a registry port such
/// as `localhost:5000/org/model` is still untagged. Mirrors `canonical_tag` in the server.
public enum ModelTag {
    /// Spells a tag the way the engine lists it.
    ///
    /// - Parameter tag: The raw tag.
    /// - Returns: The tag unchanged when its last segment has a `:`, else with `:latest`.
    public static func canonical(_ tag: String) -> String {
        let last = tag.split(separator: "/", omittingEmptySubsequences: false).last.map(String.init) ?? tag
        return last.contains(":") ? tag : "\(tag):latest"
    }
}

/// The model Sotto recommends, read from the packaged evaluation data.
///
/// One source, the same file the orchestrator reads, by the same rule as the server's
/// `load_comparison` and `recommended_tag`: the one suite `package.sh` names in
/// `EvalData/suite_version`, a file that carries both `recommended` and a `rows` list, and
/// the tag spelled the way the engine lists it. No model tag is named anywhere in the app,
/// so a new recommendation reaches the first run with the data, not with a code change. A
/// development build has no bundle and so no recommendation.
///
/// Where the server would fall back to its built-in default (a marker that names a suite
/// that is not there, or a missing or unreadable file), the app answers nil: it names no
/// model, so the step lists what is pulled and writes any choice as an explicit pick.
public enum ModelRecommendation {
    /// The file `package.sh` writes beside `comparison/`, naming the suite the orchestrator reads.
    public static let suiteMarkerName = "suite_version"

    /// Reads the recommended model tag.
    ///
    /// - Parameter evalDataDirectory: The bundle's `EvalData` directory, or nil for a
    ///   development build.
    /// - Returns: The canonical tag the orchestrator would recommend, or nil.
    public static func read(evalDataDirectory: URL?) -> String? {
        guard let evalDataDirectory,
              let file = PackagedComparison.serverSuiteFile(in: evalDataDirectory),
              let data = try? Data(contentsOf: file),
              let object = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
              let raw = object["recommended"] as? String,
              object["rows"] is [Any]
        else {
            return nil
        }
        let tag = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        return tag.isEmpty ? nil : ModelTag.canonical(tag)
    }

    /// Reads the recommendation from the running app's bundle.
    ///
    /// - Parameter bundle: The bundle to look in. Defaults to the main bundle.
    public static func read(in bundle: Bundle = .main) -> String? {
        read(evalDataDirectory: ServiceSpec.bundledEvalDataDirectory(in: bundle))
    }
}

/// Where the packaged `comparison.json` files live.
enum PackagedComparison {
    private static func comparisonDirectory(in evalDataDirectory: URL) -> URL {
        evalDataDirectory.appendingPathComponent("comparison", isDirectory: true)
    }

    /// Every suite's file, newest suite first. Only `serverSuiteFile` uses it, to find the only suite.
    static func files(in evalDataDirectory: URL) -> [URL] {
        let suites = (try? FileManager.default.contentsOfDirectory(
            at: comparisonDirectory(in: evalDataDirectory), includingPropertiesForKeys: nil
        )) ?? []
        // Compared numerically so `v10` outranks `v9`.
        return suites
            .sorted { $0.lastPathComponent.localizedStandardCompare($1.lastPathComponent) == .orderedDescending }
            .map { $0.appendingPathComponent("comparison.json") }
    }

    /// The one file the orchestrator reads: the suite named in the marker, or the only suite
    /// there is. Two suites and no marker is ambiguous, and names none.
    static func serverSuiteFile(in evalDataDirectory: URL) -> URL? {
        let marker = evalDataDirectory.appendingPathComponent(ModelRecommendation.suiteMarkerName)
        if let text = try? String(contentsOf: marker, encoding: .utf8) {
            // The server reads the suite it was built for and nothing else, so a marker is
            // followed or the answer is none: never a different suite found by guessing.
            let suite = text.trimmingCharacters(in: .whitespacesAndNewlines)
            guard !suite.isEmpty, !suite.contains("/") else {
                return nil
            }
            return comparisonDirectory(in: evalDataDirectory)
                .appendingPathComponent(suite, isDirectory: true)
                .appendingPathComponent("comparison.json")
        }
        let all = files(in: evalDataDirectory)
        return all.count == 1 ? all[0] : nil
    }
}
