// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

@testable import Supervisor
import Testing

@Suite("Engine version parsing")
struct EngineVersionTests {
    @Test("a bare version parses")
    func bare() {
        #expect(EngineVersion(parsing: "9.9.9")?.text == "9.9.9")
    }

    @Test("a leading v is dropped")
    func leadingV() {
        #expect(EngineVersion(parsing: "v9.9.9")?.text == "9.9.9")
    }

    @Test("the --version sentence parses, with trailing newline")
    func sentence() {
        #expect(EngineVersion(parsing: "ollama version is 9.9.9\n")?.text == "9.9.9")
        #expect(EngineVersion(parsing: "ollama version is v9.9.9")?.text == "9.9.9")
    }

    @Test("a client warning line before the version is ignored")
    func warningLine() {
        let output = "Warning: could not connect to a running Ollama instance\nWarning: client version is 9.9.9\n"
        #expect(EngineVersion(parsing: output)?.text == "9.9.9")
    }

    @Test("a pre-release suffix is kept, so it differs from the release")
    func preRelease() {
        let release = EngineVersion(parsing: "ollama version is 9.9.9-rc1")
        #expect(release?.text == "9.9.9-rc1")
        #expect(release != EngineVersion(parsing: "9.9.9"))
    }

    @Test("a sentence-ending period after a pre-release is not part of the version")
    func trailingPeriod() {
        #expect(EngineVersion(parsing: "the engine is 9.9.9-rc1.")?.text == "9.9.9-rc1")
        #expect(EngineVersion(parsing: "9.9.9-rc.1.")?.text == "9.9.9-rc.1")
    }

    @Test("build metadata is dropped, so it equals the release")
    func buildMetadata() {
        #expect(EngineVersion(parsing: "9.9.9+build") == EngineVersion(parsing: "9.9.9"))
    }

    @Test("client output prefers the client version line over the server's")
    func clientOutput() {
        let output = "ollama version is 9.9.0\nWarning: client version is 9.9.9\n"
        #expect(EngineVersion(parsingClientOutput: output)?.text == "9.9.9")
        #expect(EngineVersion(parsing: output)?.text == "9.9.0")
    }

    @Test("client output with one line, or no client line, uses the first match")
    func clientOutputFallback() {
        #expect(EngineVersion(parsingClientOutput: "ollama version is 9.9.9\n")?.text == "9.9.9")
        #expect(EngineVersion(parsingClientOutput: "nope") == nil)
    }

    @Test("unparseable text is nil")
    func garbage() {
        #expect(EngineVersion(parsing: "") == nil)
        #expect(EngineVersion(parsing: "not a version") == nil)
        #expect(EngineVersion(parsing: "9.9") == nil)
    }
}
