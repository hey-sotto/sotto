// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import Foundation

/// One line of the `POST /v1/eval/run` stream: per-cell progress, or the terminal
/// report (`docs/plans/2026-08-13-sotto-eval.md` Phase F).
public enum EvalEvent: Sendable, Equatable {
    /// One cell advanced (`{"type": "progress", ...}`).
    case progress(EvalProgress)
    /// The run finished and produced its report (`{"type": "report", ...}`).
    case report(EvalReport)
}

/// The eval-run surface: kicking off `sotto-eval`'s suite against a model tag and
/// watching it score.
///
/// Shaped like `pullModel`: a POST accepting `application/x-ndjson`, decoded line by
/// line as it arrives, so a multi-minute run reports progress instead of going silent
/// until the whole suite finishes.
public extension OrchestratorClient {
    private static var ndjsonMediaType: String {
        "application/x-ndjson"
    }

    /// Runs the eval suite against a model, yielding progress as each cell completes
    /// and finishing with the report.
    ///
    /// Unlike a model pull, a backend-side failure here is not a terminal line the
    /// caller has to recognize by shape: the server emits `{"type": "error", ...}`
    /// and this throws that as an `OrchestratorError.api`, so a run that cannot
    /// complete surfaces the same way any other orchestrator failure does.
    ///
    /// - Parameter request: The model, tiers, think modes, sample count, and
    ///   dimensions to run.
    /// - Returns: The run's progress and terminal report.
    nonisolated func evaluate(_ request: EvalRunRequest) -> AsyncThrowingStream<EvalEvent, Error> {
        AsyncThrowingStream { continuation in
            let task = Task {
                do {
                    try await self.runEval(request, into: continuation)
                    continuation.finish()
                } catch {
                    continuation.finish(throwing: error)
                }
            }
            continuation.onTermination = { _ in task.cancel() }
        }
    }

    /// Drives one run into `continuation`, throwing on a failed HTTP call or a
    /// backend-reported `error` line.
    private func runEval(
        _ request: EvalRunRequest,
        into continuation: AsyncThrowingStream<EvalEvent, Error>.Continuation
    ) async throws {
        let httpRequest = try await makeRequest(
            method: "POST",
            path: apiPath("/eval/run"),
            body: request,
            accept: OrchestratorClient.ndjsonMediaType
        )
        let response = try await transport.stream(httpRequest)
        guard response.status == 200 else {
            throw try await OrchestratorError.fromResponse(
                status: response.status,
                body: collect(response.lines)
            )
        }
        for try await line in response.lines {
            let trimmed = line.trimmingCharacters(in: .whitespaces)
            guard !trimmed.isEmpty else {
                continue
            }
            guard let event = try? decodeEvalLine(trimmed) else {
                // An unparseable line is a backend the client is older than: not
                // worth failing a whole run over, and the terminal report line is
                // still ahead.
                continue
            }
            switch event {
            case let .failure(message):
                throw OrchestratorError.api(status: response.status, message: message, type: nil, param: nil, code: nil)
            case let .event(evalEvent):
                continuation.yield(evalEvent)
            }
        }
    }

    /// Decodes one NDJSON line by its `type` discriminant.
    private func decodeEvalLine(_ line: String) throws -> DecodedEvalLine {
        let data = Data(line.utf8)
        let discriminant = try decoder.decode(EvalLineType.self, from: data)
        switch discriminant.type {
        case "progress":
            return try .event(.progress(decoder.decode(EvalProgress.self, from: data)))
        case "report":
            return try .event(.report(decoder.decode(EvalReportLine.self, from: data).report))
        case "error":
            let error = try decoder.decode(EvalErrorLine.self, from: data)
            return .failure(error.message)
        default:
            throw OrchestratorError.malformedResponse("unrecognized eval line type: \(discriminant.type)")
        }
    }
}

/// The result of decoding one eval NDJSON line: either an event to yield, or a
/// backend-reported failure to throw.
private enum DecodedEvalLine {
    case event(EvalEvent)
    case failure(String)
}

/// Reads only the `type` discriminant, so the client can pick the right full shape to
/// decode next.
private struct EvalLineType: Decodable {
    let type: String
}

/// The `{"type": "report", "report": {...}}` envelope.
private struct EvalReportLine: Decodable {
    let report: EvalReport
}

/// The `{"type": "error", "message": ...}` envelope.
private struct EvalErrorLine: Decodable {
    let message: String
}
