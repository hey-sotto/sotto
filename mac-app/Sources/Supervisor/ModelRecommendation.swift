// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import Foundation

/// The model Sotto recommends, read from the packaged evaluation data.
///
/// One source, the same file `EnginePin` reads: `recommended` in the bundle's
/// `EvalData/comparison/<suite>/comparison.json`. No model tag is named anywhere in the
/// app, so a new recommendation reaches the first run with the data, not with a code
/// change. A development build has no bundle and so no recommendation.
public enum ModelRecommendation {
    /// Reads the recommended model tag.
    ///
    /// - Parameter evalDataDirectory: The bundle's `EvalData` directory, or nil for a
    ///   development build.
    /// - Returns: The tag from the newest suite that names one, or nil.
    public static func read(evalDataDirectory: URL?) -> String? {
        guard let evalDataDirectory else {
            return nil
        }
        for file in PackagedComparison.files(in: evalDataDirectory) {
            guard let data = try? Data(contentsOf: file),
                  let object = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
                  let raw = object["recommended"] as? String
            else {
                continue
            }
            let tag = raw.trimmingCharacters(in: .whitespacesAndNewlines)
            if !tag.isEmpty {
                return tag
            }
        }
        return nil
    }

    /// Reads the recommendation from the running app's bundle.
    ///
    /// - Parameter bundle: The bundle to look in. Defaults to the main bundle.
    public static func read(in bundle: Bundle = .main) -> String? {
        read(evalDataDirectory: ServiceSpec.bundledEvalDataDirectory(in: bundle))
    }
}

/// Where the packaged `comparison.json` files live, newest suite first.
enum PackagedComparison {
    static func files(in evalDataDirectory: URL) -> [URL] {
        let comparison = evalDataDirectory.appendingPathComponent("comparison", isDirectory: true)
        let suites = (try? FileManager.default.contentsOfDirectory(
            at: comparison, includingPropertiesForKeys: nil
        )) ?? []
        // Compared numerically so `v10` outranks `v9`.
        return suites
            .sorted { $0.lastPathComponent.localizedStandardCompare($1.lastPathComponent) == .orderedDescending }
            .map { $0.appendingPathComponent("comparison.json") }
    }
}
