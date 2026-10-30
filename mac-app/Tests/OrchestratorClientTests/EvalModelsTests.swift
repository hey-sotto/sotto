// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import Foundation
@testable import OrchestratorClient
import XCTest

/// The eval NDJSON payload shapes `POST /v1/eval/run` streams (the plan's Phase F
/// mac-app surface): a `progress` line per task and a terminal `report` line carrying
/// the Python `EvalReport` (`dataclasses.asdict`, snake_case).
final class EvalModelsTests: XCTestCase {
    private let decoder = JSONDecoder()

    func testProgressLineDecodes() throws {
        let json = """
        {"type":"progress","cell":{"dimension":"single_step","task_id":"capital_text",\
        "think":"off"},"rate":1.0,"done":3,"total":42}
        """

        let progress = try decoder.decode(EvalProgress.self, from: Data(json.utf8))

        XCTAssertEqual(progress.type, "progress")
        XCTAssertEqual(progress.cell.dimension, "single_step")
        XCTAssertEqual(progress.cell.taskID, "capital_text")
        XCTAssertEqual(progress.cell.think, "off")
        XCTAssertEqual(progress.rate, 1.0)
        XCTAssertEqual(progress.done, 3)
        XCTAssertEqual(progress.total, 42)
    }

    func testReportLineDecodes() throws {
        let json = """
        {"type":"report","report":{"suite_version":"v1","model_tag":"gemma4:26b-mlx",\
        "think_modes":["off"],"host_label":"local","generated_at":"2026-08-13T00:00:00Z",\
        "dimensions":[{"dimension":"single_step","tasks":[{"dimension":"single_step",\
        "task_id":"capital_text","think":"off",\
        "stats":{"n":8,"passes":8,"rate":1.0,"ci_low":0.6,"ci_high":1.0,"unstable":false},\
        "latency_p50":{"first_token_ms":100.0,"first_content_ms":120.0,\
        "reasoning_onset_ms":null,"first_closed_sentence_ms":null,\
        "first_tool_call_ms":null,"total_wall_ms":null,"tokens_per_sec":null},\
        "judged":false,"request_type":"reflexive","draws":[]}]}],\
        "latency_authoritative":true,"judge_model":null,"verdict":null,"notes":[],\
        "prompt_notes_used":false,"prompt_notes_sha256":null}}
        """

        let event = try decoder.decode(EvalProgressOrReportLine.self, from: Data(json.utf8))
        let report = try XCTUnwrap(event.report)

        XCTAssertEqual(report.suiteVersion, "v1")
        XCTAssertEqual(report.modelTag, "gemma4:26b-mlx")
        XCTAssertEqual(report.thinkModes, ["off"])
        XCTAssertEqual(report.hostLabel, "local")
        XCTAssertEqual(report.generatedAt, "2026-08-13T00:00:00Z")
        XCTAssertTrue(report.latencyAuthoritative)
        XCTAssertEqual(report.notes, [])
        // A fresh single run may carry no verdict: only a comparison can compute one.
        XCTAssertNil(report.verdict)

        let dimension = try XCTUnwrap(report.dimensions.first)
        XCTAssertEqual(dimension.dimension, "single_step")
        let task = try XCTUnwrap(dimension.tasks.first)
        XCTAssertEqual(task.dimension, "single_step")
        XCTAssertEqual(task.taskID, "capital_text")
        XCTAssertEqual(task.think, "off")
        XCTAssertEqual(task.stats.sampleCount, 8)
        XCTAssertEqual(task.stats.passes, 8)
        XCTAssertEqual(task.stats.rate, 1.0)
        XCTAssertEqual(task.stats.ciLow, 0.6)
        XCTAssertEqual(task.stats.ciHigh, 1.0)
        XCTAssertFalse(task.stats.unstable)
        let latency = try XCTUnwrap(task.latencyP50)
        XCTAssertEqual(latency.firstTokenMs, 100.0)
        XCTAssertEqual(latency.firstContentMs, 120.0)
        XCTAssertNil(latency.reasoningOnsetMs)
        XCTAssertNil(latency.totalWallMs)
    }

    func testReportDecodesTheVerdictAndNoTierFields() throws {
        let json = """
        {"suite_version":"v1","model_tag":"gemma4:31b-mlx","think_modes":["off"],\
        "host_label":"local","generated_at":"2026-08-13T00:00:00Z",\
        "dimensions":[{"dimension":"single_step","tasks":[{"dimension":"single_step",\
        "task_id":"capital_text","think":"off",\
        "stats":{"n":8,"passes":8,"rate":1.0,"ci_low":0.6,"ci_high":1.0,"unstable":false},\
        "latency_p50":null,"draws":[]}]}],"latency_authoritative":false,\
        "verdict":{"code":"comparable","summary":"Comparable to the recommended model"},\
        "notes":[],"prompt_notes_used":true,"prompt_notes_sha256":"abc"}
        """

        let report = try decoder.decode(EvalReport.self, from: Data(json.utf8))

        XCTAssertEqual(report.verdict?.code, "comparable")
        XCTAssertEqual(report.verdict?.summary, "Comparable to the recommended model")
        XCTAssertEqual(report.dimensions.first?.tasks.first?.taskID, "capital_text")
    }

    func testEvalRunRequestEncodesTheSnakeCaseFields() throws {
        let request = EvalRunRequest(
            model: "gemma4:26b-mlx",
            think: ["off"],
            samples: 8,
            dimensions: ["single_step"]
        )

        let encoder = JSONEncoder()
        let body = try String(data: encoder.encode(request), encoding: .utf8)

        let text = try XCTUnwrap(body)
        XCTAssertTrue(text.contains(#""model":"gemma4:26b-mlx""#), "unexpected body: \(text)")
        XCTAssertTrue(text.contains(#""think":["off"]"#), "unexpected body: \(text)")
        XCTAssertTrue(text.contains(#""samples":8"#), "unexpected body: \(text)")
        XCTAssertTrue(text.contains(#""dimensions":["single_step"]"#), "unexpected body: \(text)")
    }

    func testRunRequestSendsNoTiers() throws {
        let request = EvalRunRequest(model: "gemma4:26b-mlx", think: ["off"], samples: 5, dimensions: nil)

        let text = try XCTUnwrap(String(data: JSONEncoder().encode(request), encoding: .utf8))

        // One model runs every turn, so a run is scored as that model and nothing else.
        XCTAssertFalse(text.contains("tiers"), "unexpected body: \(text)")
    }

    /// The server's `EvalRunRequest.dimensions` defaults to the full registry-derived
    /// dimension set only when the `dimensions` key is absent from the body; a present
    /// `[]` is read as "run zero dimensions" and the run scores nothing. So a nil
    /// `dimensions` value must encode with the key omitted entirely, not sent as `[]`
    /// or `null`.
    func testEvalRunRequestOmitsDimensionsKeyWhenNil() throws {
        let request = EvalRunRequest(
            model: "gemma4:26b-mlx",
            think: ["off"],
            samples: 5,
            dimensions: nil
        )

        let encoder = JSONEncoder()
        let data = try encoder.encode(request)
        let object = try XCTUnwrap(JSONSerialization.jsonObject(with: data) as? [String: Any])

        XCTAssertNil(object["dimensions"], "a nil dimensions must omit the key, not send null or []")
        XCTAssertEqual(object["model"] as? String, "gemma4:26b-mlx")
        XCTAssertEqual(object["samples"] as? Int, 5)
    }

    /// The mirror case: a non-nil dimensions value does include the key, so a caller
    /// that wants a narrower run than the server default still can.
    func testEvalRunRequestIncludesDimensionsKeyWhenPresent() throws {
        let request = EvalRunRequest(
            model: "gemma4:26b-mlx",
            think: ["off"],
            samples: 5,
            dimensions: ["single_step"]
        )

        let encoder = JSONEncoder()
        let data = try encoder.encode(request)
        let object = try XCTUnwrap(JSONSerialization.jsonObject(with: data) as? [String: Any])

        XCTAssertEqual(object["dimensions"] as? [String], ["single_step"])
    }
}

/// A thin helper the report test uses to decode a `{"type": "report", "report": {...}}`
/// line without pulling in the streaming client this task does not yet build.
private struct EvalProgressOrReportLine: Decodable {
    let type: String
    let report: EvalReport?
}
