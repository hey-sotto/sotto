// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import Foundation
import OrchestratorClient
import Supervisor

/// A puller that resolves the engine's address when a download starts, not when the app
/// launched, so a port changed in Settings is followed.
struct CurrentEnginePuller: EnginePulling {
    let configuration: @Sendable () -> ServiceConfiguration

    func pull(_ model: String) -> AsyncThrowingStream<ModelPullProgress, Error> {
        OllamaEnginePuller(authority: configuration().ollamaAuthority).pull(model)
    }
}

/// Whether the brain answers on loopback.
enum BrainHealth {
    /// Asks `GET /health` with a short timeout. Any failure reads as not running.
    static func isAnswering(port: Int, session: URLSession = .shared) async -> Bool {
        guard let url = URL(string: "http://127.0.0.1:\(port)/health") else {
            return false
        }
        var request = URLRequest(url: url)
        request.timeoutInterval = 2
        guard let (_, response) = try? await session.data(for: request),
              let http = response as? HTTPURLResponse
        else {
            return false
        }
        return http.statusCode == 200
    }
}
