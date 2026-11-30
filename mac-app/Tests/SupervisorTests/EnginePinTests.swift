// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import Foundation
@testable import Supervisor
import Testing

@Suite("Engine pin")
struct EnginePinTests {
    private func makeDirectory() throws -> URL {
        let root = FileManager.default.temporaryDirectory
            .appendingPathComponent("EnginePinTests-\(UUID().uuidString)", isDirectory: true)
        try FileManager.default.createDirectory(at: root, withIntermediateDirectories: true)
        return root
    }

    private func stage(_ json: String, suite: String = "v1", in root: URL) throws {
        let dir = root.appendingPathComponent("comparison/\(suite)", isDirectory: true)
        try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        try Data(json.utf8).write(to: dir.appendingPathComponent("comparison.json"))
    }

    @Test("reads pinned_engine from the staged comparison")
    func readsPin() throws {
        let root = try makeDirectory()
        defer { try? FileManager.default.removeItem(at: root) }
        try stage(#"{"pinned_engine": "9.9.9", "rows": []}"#, in: root)
        #expect(EnginePin.read(evalDataDirectory: root) == EngineVersion(text: "9.9.9"))
    }

    @Test("a dev build with no eval data has no pin")
    func noDirectory() {
        #expect(EnginePin.read(evalDataDirectory: nil) == nil)
    }

    @Test("a missing file, bad JSON, or missing key has no pin")
    func unreadable() throws {
        let root = try makeDirectory()
        defer { try? FileManager.default.removeItem(at: root) }
        #expect(EnginePin.read(evalDataDirectory: root) == nil)
        try stage("not json", in: root)
        #expect(EnginePin.read(evalDataDirectory: root) == nil)
        try stage(#"{"rows": []}"#, in: root)
        #expect(EnginePin.read(evalDataDirectory: root) == nil)
        try stage(#"{"pinned_engine": "garbage"}"#, in: root)
        #expect(EnginePin.read(evalDataDirectory: root) == nil)
    }
}
