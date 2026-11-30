// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import Foundation
@testable import Supervisor
import Testing

@Suite("Model recommendation")
struct ModelRecommendationTests {
    private func makeDirectory() throws -> URL {
        let root = FileManager.default.temporaryDirectory
            .appendingPathComponent("ModelRecommendationTests-\(UUID().uuidString)", isDirectory: true)
        try FileManager.default.createDirectory(at: root, withIntermediateDirectories: true)
        return root
    }

    private func stage(_ json: String, suite: String = "v1", in root: URL) throws {
        let dir = root.appendingPathComponent("comparison/\(suite)", isDirectory: true)
        try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        try Data(json.utf8).write(to: dir.appendingPathComponent("comparison.json"))
    }

    @Test("reads recommended from the staged comparison")
    func readsRecommendation() throws {
        let root = try makeDirectory()
        defer { try? FileManager.default.removeItem(at: root) }
        try stage(#"{"recommended": "fake-model:1b", "pinned_engine": "9.9.9"}"#, in: root)
        #expect(ModelRecommendation.read(evalDataDirectory: root) == "fake-model:1b")
    }

    @Test("a dev build with no eval data has no recommendation")
    func noDirectory() {
        #expect(ModelRecommendation.read(evalDataDirectory: nil) == nil)
    }

    @Test("a missing file, bad JSON, missing key, or blank value has no recommendation")
    func unreadable() throws {
        let root = try makeDirectory()
        defer { try? FileManager.default.removeItem(at: root) }
        #expect(ModelRecommendation.read(evalDataDirectory: root) == nil)
        try stage("not json", in: root)
        #expect(ModelRecommendation.read(evalDataDirectory: root) == nil)
        try stage(#"{"rows": []}"#, in: root)
        #expect(ModelRecommendation.read(evalDataDirectory: root) == nil)
        try stage(#"{"recommended": "  "}"#, in: root)
        #expect(ModelRecommendation.read(evalDataDirectory: root) == nil)
    }

    @Test("the newest suite wins by number, so v10 beats v9")
    func numericSuiteOrder() throws {
        let root = try makeDirectory()
        defer { try? FileManager.default.removeItem(at: root) }
        try stage(#"{"recommended": "fake-model:9b"}"#, suite: "v9", in: root)
        try stage(#"{"recommended": "fake-model:10b"}"#, suite: "v10", in: root)
        #expect(ModelRecommendation.read(evalDataDirectory: root) == "fake-model:10b")
    }
}
