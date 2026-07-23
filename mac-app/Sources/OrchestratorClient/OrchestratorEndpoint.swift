// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import Foundation

/// Constants of the orchestrator data plane the mac-app talks to.
///
/// The orchestrator serves its OpenAI-compatible surface and its management REST
/// surface on a loopback HTTP port (`docs/specs/transport.md` section 1: the Mac
/// sidecar forwards trusted peer streams to `127.0.0.1:8000`). The mac-app runs on
/// that same Mac, so it reaches the orchestrator directly on loopback rather than
/// through the iroh hop, which exists to carry the *phone* across the network. See
/// `OrchestratorClient` for why the peer header still gets stamped.
public enum OrchestratorConstants {
    /// The orchestrator's loopback base URL (`docs/specs/config-and-secrets.md`).
    public static let defaultBaseURL = URL(string: "http://127.0.0.1:8000")!

    /// The header the sidecar stamps with the dialing peer's iroh EndpointId, and
    /// which the orchestrator requires on every non-probe request (audio.md 2.1).
    public static let peerHeader = "X-Sotto-Peer"

    /// The response header echoing the resolved project (api.md section 7.4).
    public static let projectHeader = "X-Sotto-Project-Id"

    /// The response header echoing the resolved chat (api.md section 7.4).
    public static let chatHeader = "X-Sotto-Chat-Id"

    /// The prefix of the versioned API surface (`docs/specs/api.md` section 2).
    public static let apiPrefix = "/v1"

    /// The terminal SSE sentinel, the raw six characters and not JSON (api.md 8.2).
    public static let doneSentinel = "[DONE]"

    /// The literal `project_id` value that scopes a chat list to project-less chats
    /// (`docs/specs/data-and-rest.md` section 4.5).
    public static let projectLessLiteral = "none"
}

/// Where the orchestrator lives, and how to build a URL against it.
///
/// A value type so a test, a preview, or a future non-default deployment can point
/// the client somewhere else without touching the client itself.
public struct OrchestratorEndpoint: Sendable {
    /// The scheme, host, and port the orchestrator is reachable at.
    public let baseURL: URL

    /// Creates an endpoint.
    ///
    /// - Parameter baseURL: The orchestrator base URL. Defaults to loopback.
    public init(baseURL: URL = OrchestratorConstants.defaultBaseURL) {
        self.baseURL = baseURL
    }

    /// The orchestrator on loopback at a given port.
    ///
    /// The port is operator-editable in the mac-app (`SOTTO_ORCH_PORT`), so a client on
    /// the same Mac has to be built from the configured value rather than the constant.
    ///
    /// - Parameter port: The port the orchestrator binds.
    /// - Returns: The loopback endpoint, falling back to the default base URL if the
    ///   port does not compose into a URL at all.
    public static func loopback(port: Int) -> OrchestratorEndpoint {
        guard let url = URL(string: "http://127.0.0.1:\(port)") else {
            return OrchestratorEndpoint()
        }
        return OrchestratorEndpoint(baseURL: url)
    }

    /// Builds an absolute URL for one API path.
    ///
    /// Path components are percent-encoded, so an id carrying a slash or a space
    /// cannot escape its position and address a different resource.
    ///
    /// - Parameters:
    ///   - path: The absolute path, for example `/v1/chats`.
    ///   - query: Query items to append, in order. Empty means no query string.
    /// - Returns: The absolute URL to request.
    /// - Throws: `OrchestratorError.transport` if the pieces do not compose into a
    ///   valid URL, which can only happen with a malformed base URL.
    func url(path: String, query: [URLQueryItem] = []) throws -> URL {
        guard var components = URLComponents(url: baseURL, resolvingAgainstBaseURL: false) else {
            throw OrchestratorError.transport("malformed base URL: \(baseURL)")
        }
        // `percentEncodedPath`, not `path`: the `path` setter re-encodes what it is
        // given, which would turn an already-escaped id's `%20` into `%2520`.
        components.percentEncodedPath = path
        components.queryItems = query.isEmpty ? nil : query
        guard let url = components.url else {
            throw OrchestratorError.transport("could not build a URL for \(path)")
        }
        return url
    }
}

/// Percent-encodes one path component so it cannot alter the request's path.
///
/// - Parameter component: A raw identifier, for example a chat id.
/// - Returns: The component with everything outside the unreserved set escaped.
func escapePathComponent(_ component: String) -> String {
    // `urlPathAllowed` permits `/`, which is exactly the character an id must not be
    // able to smuggle in, so the slash is removed from the allowed set.
    var allowed = CharacterSet.urlPathAllowed
    allowed.remove("/")
    return component.addingPercentEncoding(withAllowedCharacters: allowed) ?? component
}
