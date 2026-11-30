// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

@testable import Supervisor
import Testing

@Suite("Engine status")
struct EngineStatusTests {
    private let pin = EngineVersion(text: "9.9.9")

    @Test("the pinned version is a match with no note")
    func match() {
        let status = EngineStatus.assess(running: EngineVersion(text: "9.9.9"), pin: pin)
        #expect(status == .matches)
        #expect(status.note == nil)
        #expect(status.guide == nil)
    }

    @Test("an older engine is a note naming both versions")
    func older() {
        let status = EngineStatus.assess(running: EngineVersion(text: "9.9.1"), pin: pin)
        #expect(status == .differs(running: EngineVersion(text: "9.9.1"), pinned: pin))
        #expect(status.note == "Model engine 9.9.1 is running; Sotto is tested with 9.9.9.")
    }

    @Test("a newer engine reads the same, so the note covers both directions")
    func newer() {
        let status = EngineStatus.assess(running: EngineVersion(text: "10.0.0"), pin: pin)
        #expect(status.note == "Model engine 10.0.0 is running; Sotto is tested with 9.9.9.")
    }

    @Test("an unknown version shows nothing")
    func unknown() {
        let status = EngineStatus.assess(running: nil, pin: pin)
        #expect(status == .unknown)
        #expect(status.note == nil)
        #expect(status.guide == nil)
    }

    @Test("no pin, in a dev build, shows nothing whatever runs")
    func noPin() {
        let status = EngineStatus.assess(running: EngineVersion(text: "1.2.3"), pin: nil)
        #expect(status == .unpinned)
        #expect(status.note == nil)
        #expect(status.guide == nil)
    }

    @Test("an absent engine names the pin and links its release page")
    func absent() throws {
        let status = EngineStatus.absent(pin: pin)
        #expect(status.note == "No model engine found. Sotto is tested with Ollama 9.9.9.")
        let guide = try #require(status.guide)
        #expect(guide.url.absoluteString == "https://github.com/ollama/ollama/releases/tag/v9.9.9")
        #expect(guide.label == "Get Ollama 9.9.9")
    }

    @Test("a mismatch also links the pinned release")
    func differsGuide() throws {
        let status = EngineStatus.assess(running: EngineVersion(text: "1.0.0"), pin: pin)
        let guide = try #require(status.guide)
        #expect(guide.url.absoluteString == "https://github.com/ollama/ollama/releases/tag/v9.9.9")
    }

    @Test("an absent engine with no pin shows nothing")
    func absentUnpinned() {
        #expect(EngineStatus.absent(pin: nil) == .unpinned)
    }

    @Test("a binary that differs says installed, not running, and names both versions")
    func installedDiffers() throws {
        let older = EngineStatus.assess(installed: EngineVersion(text: "9.9.1"), pin: pin)
        #expect(older == .differsInstalled(installed: EngineVersion(text: "9.9.1"), pinned: pin))
        #expect(older.note == "Model engine 9.9.1 is installed; Sotto is tested with 9.9.9.")
        let newer = EngineStatus.assess(installed: EngineVersion(text: "10.0.0"), pin: pin)
        #expect(newer.note == "Model engine 10.0.0 is installed; Sotto is tested with 9.9.9.")
        let guide = try #require(older.guide)
        #expect(guide.url.absoluteString == "https://github.com/ollama/ollama/releases/tag/v9.9.9")
    }

    @Test("an installed binary at the pin matches, and unreadable or unpinned say nothing")
    func installedOthers() {
        #expect(EngineStatus.assess(installed: EngineVersion(text: "9.9.9"), pin: pin) == .matches)
        #expect(EngineStatus.assess(installed: nil, pin: pin) == .unknown)
        #expect(EngineStatus.assess(installed: EngineVersion(text: "1.0.0"), pin: nil) == .unpinned)
    }
}
