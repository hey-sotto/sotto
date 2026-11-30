// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import Foundation

/// The model engine version Sotto is tested with.
///
/// The pin has one source: `pinned_engine` in the packaged `comparison.json`, which the
/// evaluation tooling writes and `package.sh` stages under the bundle's `EvalData`
/// directory (`comparison/<suite>/comparison.json`). Nothing here, or anywhere else in the
/// app, names a version, so the app follows whatever the file says.
public enum EnginePin {
    /// Reads the pinned engine version.
    ///
    /// - Parameter evalDataDirectory: The bundle's `EvalData` directory, or nil for a
    ///   development build, which has no pin.
    /// - Returns: The pinned version, or nil when there is no readable, valid pin.
    public static func read(evalDataDirectory: URL?) -> EngineVersion? {
        guard let evalDataDirectory else {
            return nil
        }
        // The same one-suite rule as the recommendation: the suite the marker names.
        guard let file = PackagedComparison.serverSuiteFile(in: evalDataDirectory) else {
            return nil
        }
        return pin(inFile: file)
    }

    private static func pin(inFile file: URL) -> EngineVersion? {
        guard let data = try? Data(contentsOf: file),
              let object = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
              let raw = object["pinned_engine"] as? String
        else {
            return nil
        }
        return EngineVersion(parsing: raw)
    }

    /// Reads the pin from the running app's bundle.
    ///
    /// - Parameter bundle: The bundle to look in. Defaults to the main bundle.
    public static func read(in bundle: Bundle = .main) -> EngineVersion? {
        read(evalDataDirectory: ServiceSpec.bundledEvalDataDirectory(in: bundle))
    }
}
