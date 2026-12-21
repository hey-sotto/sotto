// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

@testable import SottoWorkspace
import XCTest

final class LicenseNoticesTests: XCTestCase {
    private func entry(_ fragment: String) throws -> LicenseNotice {
        try XCTUnwrap(LicenseNotices.all.first { $0.name.contains(fragment) }, "no entry for \(fragment)")
    }

    func testTheMacTranscriptionComponentsAreAllListed() throws {
        let parakeet = try entry("Parakeet")
        XCTAssertEqual(parakeet.license, "CC-BY-4.0")
        XCTAssertTrue(parakeet.text.contains("NVIDIA"))
        XCTAssertTrue(parakeet.link.absoluteString.contains("huggingface.co/nvidia/parakeet-tdt-0.6b-v2"))
        XCTAssertTrue(parakeet.text.contains("creativecommons.org/licenses/by/4.0"))

        XCTAssertEqual(try entry("sherpa-onnx").license, "Apache-2.0")
        XCTAssertEqual(try entry("libopus").license, "BSD-3-Clause")
    }

    func testTheRecognizerShipsNoFFmpegOrPyAV() {
        XCTAssertFalse(LicenseNotices.all.contains { $0.name.contains("FFmpeg") || $0.name.contains("PyAV") })
    }

    func testNoEntryIsEmptyAndNoneUsesAnEmDash() {
        for notice in LicenseNotices.all {
            XCTAssertFalse(notice.name.isEmpty)
            XCTAssertFalse(notice.license.isEmpty)
            XCTAssertFalse(notice.text.isEmpty, notice.name)
            XCTAssertFalse((notice.name + notice.text).contains("\u{2014}"), notice.name)
        }
    }
}
