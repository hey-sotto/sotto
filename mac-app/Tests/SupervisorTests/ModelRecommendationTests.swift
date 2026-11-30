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
        try stage(#"{"recommended": "fake-model:1b", "rows": [], "pinned_engine": "9.9.9"}"#, in: root)
        #expect(ModelRecommendation.read(evalDataDirectory: root) == "fake-model:1b")
    }

    @Test("a dev build with no eval data has no recommendation")
    func noDirectory() {
        #expect(ModelRecommendation.read(evalDataDirectory: nil) == nil)
    }

    @Test("a missing file, bad JSON, missing key, blank value, or no rows has no recommendation")
    func unreadable() throws {
        let root = try makeDirectory()
        defer { try? FileManager.default.removeItem(at: root) }
        #expect(ModelRecommendation.read(evalDataDirectory: root) == nil)
        try stage("not json", in: root)
        #expect(ModelRecommendation.read(evalDataDirectory: root) == nil)
        try stage(#"{"rows": []}"#, in: root)
        #expect(ModelRecommendation.read(evalDataDirectory: root) == nil)
        try stage(#"{"recommended": "  ", "rows": []}"#, in: root)
        #expect(ModelRecommendation.read(evalDataDirectory: root) == nil)
        // The server drops a file with no rows list, so the app must not name a model the
        // brain would not.
        try stage(#"{"recommended": "fake-model:1b"}"#, in: root)
        #expect(ModelRecommendation.read(evalDataDirectory: root) == nil)
    }

    @Test("the suite the packager names wins, not the newest one")
    func namedSuiteWins() throws {
        let root = try makeDirectory()
        defer { try? FileManager.default.removeItem(at: root) }
        try stage(#"{"recommended": "fake-model:9b", "rows": []}"#, suite: "v9", in: root)
        try stage(#"{"recommended": "fake-model:10b", "rows": []}"#, suite: "v10", in: root)
        try Data("v9\n".utf8).write(to: root.appendingPathComponent(ModelRecommendation.suiteMarkerName))
        #expect(ModelRecommendation.read(evalDataDirectory: root) == "fake-model:9b")
    }

    @Test("two suites and no marker is ambiguous, so there is no recommendation")
    func twoSuitesNoMarker() throws {
        let root = try makeDirectory()
        defer { try? FileManager.default.removeItem(at: root) }
        try stage(#"{"recommended": "fake-model:9b", "rows": []}"#, suite: "v9", in: root)
        try stage(#"{"recommended": "fake-model:10b", "rows": []}"#, suite: "v10", in: root)
        #expect(ModelRecommendation.read(evalDataDirectory: root) == nil)
    }

    @Test("a bare name gains :latest, the way the server spells it")
    func bareNameCanonical() throws {
        let root = try makeDirectory()
        defer { try? FileManager.default.removeItem(at: root) }
        try stage(#"{"recommended": "fake-model", "rows": []}"#, in: root)
        #expect(ModelRecommendation.read(evalDataDirectory: root) == "fake-model:latest")
        #expect(ModelTag.canonical("localhost:5000/org/fake") == "localhost:5000/org/fake:latest")
        #expect(ModelTag.canonical("org/fake:2b") == "org/fake:2b")
    }

    @Test("a marker naming a missing suite gives nothing, never the only suite there is")
    func markerNamesMissingSuite() throws {
        let root = try makeDirectory()
        defer { try? FileManager.default.removeItem(at: root) }
        try stage(#"{"recommended": "fake-model:9b", "rows": []}"#, suite: "v9", in: root)
        try Data("v10\n".utf8).write(to: root.appendingPathComponent(ModelRecommendation.suiteMarkerName))
        #expect(ModelRecommendation.read(evalDataDirectory: root) == nil)
    }

    @Test("a marker that is empty or not a suite name gives nothing, never a guess")
    func unusableMarker() throws {
        let root = try makeDirectory()
        defer { try? FileManager.default.removeItem(at: root) }
        try stage(#"{"recommended": "fake-model:9b", "rows": []}"#, suite: "v9", in: root)
        let marker = root.appendingPathComponent(ModelRecommendation.suiteMarkerName)
        for text in ["", "  \n", "../v9\n", "a/b"] {
            try Data(text.utf8).write(to: marker)
            #expect(ModelRecommendation.read(evalDataDirectory: root) == nil, "marker \(text.debugDescription)")
        }
    }
}
