// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import Foundation
@testable import SottoWorkspace
import Testing

/// Guards the one contract `PackagedBaselines` and `scripts/package.sh` must never
/// drift apart on: where the reference eval reports live inside the built bundle.
///
/// `package.sh` stages them at `Contents/Resources/EvalBaselines`
/// (`docs/plans/2026-08-13-sotto-eval.md` Task F8); `PackagedBaselines(bundle:)` reads
/// them from `bundle.resourceURL`, which macOS already points at `Contents/Resources`,
/// plus the `baselinesDirectoryName` subdirectory. So the only thing that can drift is
/// that one path segment, and this test pins it against the packaging script's own
/// source rather than trusting the two to agree by inspection.
@Suite("Packaged baselines path guard")
struct PackagedBaselinesPathGuardTests {
    @Test("PackagedBaselines reads the resources subdirectory package.sh stages")
    func directoryNameMatchesWhatPackageScriptStages() {
        // The bundled directory name is not "baselines" or "eval-baselines"; it must be
        // exactly what the script's destination path names, byte for byte.
        #expect(PackagedBaselines.baselinesDirectoryName == "EvalBaselines")
    }

    @Test("package.sh actually stages into Contents/Resources/EvalBaselines")
    func packageScriptStagesTheSamePath() throws {
        let script = try packageScriptSource()

        // package.sh builds this from $contents_dir/Resources/<name>, so the resources
        // subdirectory name it writes has to be the same string PackagedBaselines reads.
        #expect(script.contains("eval_baselines_dest=\"$contents_dir/Resources/EvalBaselines\""))
        #expect(script.contains(PackagedBaselines.baselinesDirectoryName))
    }

    /// Reads `mac-app/scripts/package.sh`'s source, relative to this test file rather
    /// than the working directory, so `swift test` finds it regardless of where it is
    /// invoked from.
    private func packageScriptSource() throws -> String {
        let scriptURL = URL(fileURLWithPath: #filePath)
            .deletingLastPathComponent() // SottoWorkspaceTests
            .deletingLastPathComponent() // Tests
            .deletingLastPathComponent() // mac-app
            .appendingPathComponent("scripts/package.sh") // mac-app/scripts/package.sh
        return try String(contentsOf: scriptURL, encoding: .utf8)
    }
}
