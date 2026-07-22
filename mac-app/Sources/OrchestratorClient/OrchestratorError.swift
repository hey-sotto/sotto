// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import Foundation

/// Everything the data-plane client can fail with.
///
/// The orchestrator returns exactly one error shape, streamed or not
/// (`docs/specs/api.md` section 9)::
///
///     {"error": {"message": ..., "type": ..., "param": ..., "code": ...}}
///
/// so `api` carries that envelope verbatim alongside the HTTP status. Callers branch
/// on `code`, never on `message`.
public enum OrchestratorError: Error, Equatable {
    /// The orchestrator refused the request. `type`, `param`, and `code` are null
    /// when the failure did not carry an envelope (a proxy error page, say).
    case api(status: Int, message: String, type: String?, param: String?, code: String?)

    /// The request never reached the orchestrator, or the connection failed.
    case transport(String)

    /// A 2xx response whose body was not the shape the contract promises.
    case malformedResponse(String)

    /// A completion stream ended without the terminal `data: [DONE]` sentinel, which
    /// is the definitive "turn completed" signal (api.md section 8.2). A stream that
    /// stops early is a failed turn, not a short reply.
    case truncatedStream
}

/// The wire form of the error envelope (api.md section 9).
struct ErrorEnvelope: Decodable {
    struct Body: Decodable {
        let message: String
        let type: String?
        let param: String?
        let code: String?
    }

    let error: Body
}

extension OrchestratorError {
    /// Maps a failed HTTP response onto an `api` error, decoding the envelope when
    /// the body carries one and falling back to the raw body otherwise.
    ///
    /// - Parameters:
    ///   - status: The HTTP status code.
    ///   - body: The raw response body.
    /// - Returns: The `api` error to throw.
    static func fromResponse(status: Int, body: Data) -> OrchestratorError {
        if let envelope = try? JSONDecoder().decode(ErrorEnvelope.self, from: body) {
            return .api(
                status: status,
                message: envelope.error.message,
                type: envelope.error.type,
                param: envelope.error.param,
                code: envelope.error.code
            )
        }
        let text = String(data: body, encoding: .utf8) ?? ""
        let message = text.isEmpty ? "HTTP \(status)" : text
        return .api(status: status, message: message, type: nil, param: nil, code: nil)
    }
}
