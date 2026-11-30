// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import Foundation
@testable import SottoWorkspace
import Testing

@Suite("Persisted model pick")
struct ModelPickStoreTests {
    private func makeFile() -> URL {
        FileManager.default.temporaryDirectory
            .appendingPathComponent("ModelPickStoreTests-\(UUID().uuidString)", isDirectory: true)
            .appendingPathComponent("model_prefs.json")
    }

    @Test("no file means nothing has been picked")
    func absentFile() {
        let store = FileModelPickStore(file: makeFile())
        #expect(store.current() == nil)
    }

    @Test("a pick is written in the orchestrator's own schema, creating the directory")
    func writesActiveKey() throws {
        let file = makeFile()
        defer { try? FileManager.default.removeItem(at: file.deletingLastPathComponent()) }
        let store = FileModelPickStore(file: file)

        try store.save("fake-model:1b")

        let object = try JSONSerialization.jsonObject(with: Data(contentsOf: file)) as? [String: Any]
        #expect(object?["active"] as? String == "fake-model:1b")
        #expect(object?.count == 1)
        #expect(store.current() == "fake-model:1b")
    }

    @Test("clearing writes a null pick, as the server's own clear does")
    func clearsWithNull() throws {
        let file = makeFile()
        defer { try? FileManager.default.removeItem(at: file.deletingLastPathComponent()) }
        let store = FileModelPickStore(file: file)
        try store.save("fake-model:1b")

        try store.save(nil)

        let object = try JSONSerialization.jsonObject(with: Data(contentsOf: file)) as? [String: Any]
        #expect(object?["active"] is NSNull)
        #expect(store.current() == nil)
    }

    @Test("a malformed file reads as no pick, never as an error")
    func malformedFile() throws {
        let file = makeFile()
        defer { try? FileManager.default.removeItem(at: file.deletingLastPathComponent()) }
        try FileManager.default.createDirectory(
            at: file.deletingLastPathComponent(), withIntermediateDirectories: true
        )
        try Data("not json".utf8).write(to: file)
        #expect(FileModelPickStore(file: file).current() == nil)
    }

    @Test("the default location is the orchestrator's data directory, never the working directory")
    func defaultLocation() {
        let path = FileModelPickStore.defaultFile.path
        #expect(path.hasSuffix("/Library/Application Support/SOTTO/model_prefs.json"))
        #expect(path.hasPrefix("/"))
    }

    @Test("no temp file is left beside a finished write")
    func noTempLeftBehind() throws {
        let file = makeFile()
        defer { try? FileManager.default.removeItem(at: file.deletingLastPathComponent()) }
        try FileModelPickStore(file: file).save("fake-model:1b")
        let names = try FileManager.default.contentsOfDirectory(atPath: file.deletingLastPathComponent().path)
        #expect(names == ["model_prefs.json"])
    }

    @Test("the write never touches the server's own temp file name")
    func leavesServerTempAlone() throws {
        let file = makeFile()
        let directory = file.deletingLastPathComponent()
        defer { try? FileManager.default.removeItem(at: directory) }
        try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
        // The server's writer uses `<file>.tmp`; a phone pick can be mid-write when the app saves.
        let serverTemp = directory.appendingPathComponent("model_prefs.json.tmp")
        try Data("server-in-flight".utf8).write(to: serverTemp)

        try FileModelPickStore(file: file).save("fake-model:1b")

        #expect(try String(contentsOf: serverTemp, encoding: .utf8) == "server-in-flight")
        #expect(FileModelPickStore(file: file).current() == "fake-model:1b")
    }
}
