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

    @Test("the suite named in the suite_version marker wins, even when it is not the newest")
    func markerNamesTheSuite() throws {
        let root = try makeDirectory()
        defer { try? FileManager.default.removeItem(at: root) }
        try stage(#"{"pinned_engine": "9.9.1"}"#, suite: "v9", in: root)
        try stage(#"{"pinned_engine": "9.9.2"}"#, suite: "v10", in: root)
        try Data("v9\n".utf8).write(to: root.appendingPathComponent("suite_version"))
        #expect(EnginePin.read(evalDataDirectory: root) == EngineVersion(text: "9.9.1"))
    }

    @Test("two suites and no marker name no pin, the way the recommendation names none")
    func ambiguousWithoutMarker() throws {
        let root = try makeDirectory()
        defer { try? FileManager.default.removeItem(at: root) }
        try stage(#"{"pinned_engine": "9.9.1"}"#, suite: "v9", in: root)
        try stage(#"{"pinned_engine": "9.9.2"}"#, suite: "v10", in: root)
        #expect(EnginePin.read(evalDataDirectory: root) == nil)
    }

    @Test("it reads the pin from the real bundle layout, Contents/Resources/EvalData")
    func readsFromBundle() throws {
        let root = try makeDirectory()
        defer { try? FileManager.default.removeItem(at: root) }
        let app = root.appendingPathComponent("Sotto.app", isDirectory: true)
        let contents = app.appendingPathComponent("Contents", isDirectory: true)
        let resources = contents.appendingPathComponent("Resources", isDirectory: true)
        try FileManager.default.createDirectory(at: resources, withIntermediateDirectories: true)
        let plist: [String: Any] = [
            "CFBundleIdentifier": "com.doyled-it.sotto.pin-tests",
            "CFBundleExecutable": "Sotto",
            "CFBundlePackageType": "APPL",
        ]
        try PropertyListSerialization.data(fromPropertyList: plist, format: .xml, options: 0)
            .write(to: contents.appendingPathComponent("Info.plist"))
        try stage(
            #"{"pinned_engine": "9.9.9"}"#,
            in: resources.appendingPathComponent(ServiceSpec.evalDataDirectoryName, isDirectory: true)
        )
        let bundle = try #require(Bundle(url: app))
        #expect(EnginePin.read(in: bundle) == EngineVersion(text: "9.9.9"))
    }

    @Test("a bundle without eval data has no pin")
    func bundleWithoutEvalData() throws {
        let root = try makeDirectory()
        defer { try? FileManager.default.removeItem(at: root) }
        let app = root.appendingPathComponent("Bare.app/Contents/Resources", isDirectory: true)
        try FileManager.default.createDirectory(at: app, withIntermediateDirectories: true)
        let plist: [String: Any] = [
            "CFBundleIdentifier": "x.y", "CFBundleExecutable": "B", "CFBundlePackageType": "APPL",
        ]
        try PropertyListSerialization.data(fromPropertyList: plist, format: .xml, options: 0)
            .write(to: root.appendingPathComponent("Bare.app/Contents/Info.plist"))
        let bundle = try #require(Bundle(url: root.appendingPathComponent("Bare.app")))
        #expect(EnginePin.read(in: bundle) == nil)
    }
}
