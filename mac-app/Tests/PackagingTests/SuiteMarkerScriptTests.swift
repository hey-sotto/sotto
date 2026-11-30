// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import Foundation
import XCTest

/// Pins the one line of `package.sh` the app's first-run recommendation depends on.
final class SuiteMarkerScriptTests: XCTestCase {
    func testPackageScriptWritesTheSuiteMarkerFromTheSuiteVersion() throws {
        let scriptURL = URL(fileURLWithPath: #filePath)
            .deletingLastPathComponent() // PackagingTests
            .deletingLastPathComponent() // Tests
            .deletingLastPathComponent() // mac-app
            .appendingPathComponent("scripts/package.sh")
        let script = try String(contentsOf: scriptURL, encoding: .utf8)
        // ModelRecommendation reads this file to pick the suite the orchestrator reads.
        XCTAssertTrue(
            script.contains(#"printf '%s\n' "$eval_suite_version" > "$eval_data_dest/suite_version""#),
            "package.sh must write EvalData/suite_version from $eval_suite_version"
        )
    }
}
