// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

import Foundation

/// The operator-configurable half of the fleet's launch specs.
///
/// Everything here has a documented contract in `docs/specs/config-and-secrets.md`
/// section 4, and nothing else is configurable: a knob whose consuming service has no
/// published environment variable would be a setting that silently does nothing. That
/// is why the optional speech services (the recognizer, Kokoro) carry no port here; they are
/// not in the default fleet and their bind contract is not a published one.
///
/// The empty string means "unset", not "set to empty". An unset relay URL leaves the
/// variable out of the spec entirely so the service keeps its own default (the n0
/// community relays), rather than being pinned to whatever the app happened to guess.
/// There is no model setting: the orchestrator picks its model from its own prefs, and
/// the Models pane writes them.
public struct ServiceConfiguration: Sendable, Equatable, Codable {
    /// Port the orchestrator's FastAPI app binds on loopback (`SOTTO_ORCH_PORT`).
    public var orchestratorPort: Int
    /// Port native Ollama serves on (`OLLAMA_HOST`), for the engine and its client.
    public var ollamaPort: Int
    /// UDP port the sidecar binds for QUIC (`SOTTO_IROH_BIND_PORT`). 0 is ephemeral,
    /// which is the default direct-or-relay posture; a fixed port is only for the
    /// forwarded, directly-reachable posture (transport.md section 6.4).
    public var irohBindPort: Int
    /// The relay used when two peers cannot punch a direct path
    /// (`SOTTO_IROH_RELAY_URL`). Empty uses the default community relays.
    public var relayURL: String
    /// An explicit `OLLAMA_HOST` the orchestrator sends model requests to
    /// (`OLLAMA_HOST`). Empty means the orchestrator talks to native Ollama directly
    /// at `ollamaAuthority`; a value here routes it through a front such as an
    /// observability proxy that in turn forwards to Ollama. Only the orchestrator's
    /// client target moves; the Ollama service itself still binds `ollamaAuthority`.
    public var ollamaHostOverride: String
    /// The API key the orchestrator presents to the `ollamaHostOverride` front
    /// (`SOTTO_OLLAMA_API_KEY`). Empty when the front needs none. Stored with the
    /// local configuration; it is the operator's own key for a proxy they run.
    public var ollamaApiKey: String
    /// Whether sotto runs the model engine itself rather than adopting an already-running
    /// external Ollama. Off by default (adopt a healthy external instance, avoiding a port
    /// clash, #380). On makes the supervisor own the `ollama serve` agent, which is the way
    /// to guarantee its version and env (keep-alive, MLX-capable binary); it requires no
    /// competing external Ollama on the port. Consumed by `ServiceSpec.ollama` as the
    /// negation of `adoptExternal`.
    public var manageModelEngine: Bool
    /// Whether the orchestrator dispatches tools (`SOTTO_TOOLS_ENABLED`). On by default:
    /// the orchestrator itself defaults it off, so a deployment that never sets it
    /// makes no tool callable (each is listed to the model as unavailable). Off leaves the
    /// variable out entirely.
    public var toolsEnabled: Bool
    /// The SearXNG instance behind `web_search` (`SOTTO_SEARXNG_URL`). Empty means
    /// unset, which leaves the variable out and `web_search` withheld from the model.
    public var searxngURL: String

    /// Creates a configuration. Every parameter defaults to the native posture.
    ///
    /// - Parameters:
    ///   - orchestratorPort: The orchestrator's loopback port.
    ///   - ollamaPort: Native Ollama's port.
    ///   - irohBindPort: The sidecar's QUIC bind port, 0 for ephemeral.
    ///   - relayURL: The iroh relay URL, empty for the default relays.
    ///   - ollamaHostOverride: An explicit `OLLAMA_HOST` for the orchestrator, empty
    ///     to talk to native Ollama directly.
    ///   - ollamaApiKey: The API key for the override front, empty when none.
    ///   - manageModelEngine: Whether sotto owns the Ollama agent rather than adopting
    ///     an external one. Off by default.
    ///   - toolsEnabled: Whether the orchestrator dispatches tools. On by default.
    ///   - searxngURL: The SearXNG URL for `web_search`, empty for none.
    public init(
        orchestratorPort: Int = 8000,
        ollamaPort: Int = 11434,
        irohBindPort: Int = 0,
        relayURL: String = "",
        ollamaHostOverride: String = "",
        ollamaApiKey: String = "",
        manageModelEngine: Bool = false,
        toolsEnabled: Bool = true,
        searxngURL: String = ""
    ) {
        self.orchestratorPort = orchestratorPort
        self.ollamaPort = ollamaPort
        self.irohBindPort = irohBindPort
        self.relayURL = relayURL
        self.ollamaHostOverride = ollamaHostOverride
        self.ollamaApiKey = ollamaApiKey
        self.manageModelEngine = manageModelEngine
        self.toolsEnabled = toolsEnabled
        self.searxngURL = searxngURL
    }

    /// Decodes a configuration, tolerating older persisted forms that predate a field.
    ///
    /// A config saved before `ollamaHostOverride` / `ollamaApiKey` existed simply omits
    /// those keys; `decodeIfPresent` defaults them to unset rather than failing the whole
    /// load and resetting every other knob.
    public init(from decoder: Decoder) throws {
        let values = try decoder.container(keyedBy: CodingKeys.self)
        let fallback = ServiceConfiguration.defaults
        orchestratorPort = try values.decodeIfPresent(Int.self, forKey: .orchestratorPort) ?? fallback.orchestratorPort
        ollamaPort = try values.decodeIfPresent(Int.self, forKey: .ollamaPort) ?? fallback.ollamaPort
        irohBindPort = try values.decodeIfPresent(Int.self, forKey: .irohBindPort) ?? fallback.irohBindPort
        relayURL = try values.decodeIfPresent(String.self, forKey: .relayURL) ?? fallback.relayURL
        ollamaHostOverride = try values.decodeIfPresent(String.self, forKey: .ollamaHostOverride)
            ?? fallback.ollamaHostOverride
        ollamaApiKey = try values.decodeIfPresent(String.self, forKey: .ollamaApiKey) ?? fallback.ollamaApiKey
        manageModelEngine = try values.decodeIfPresent(Bool.self, forKey: .manageModelEngine)
            ?? fallback.manageModelEngine
        toolsEnabled = try values.decodeIfPresent(Bool.self, forKey: .toolsEnabled) ?? fallback.toolsEnabled
        searxngURL = try values.decodeIfPresent(String.self, forKey: .searxngURL) ?? fallback.searxngURL
    }

    /// The native macOS posture: the config-and-secrets.md section 11 defaults.
    public static let defaults = ServiceConfiguration()

    /// The `host:port` the orchestrator binds, which is also what the sidecar bridges
    /// accepted peer tunnels to (`SOTTO_SIDECAR_BACKEND`).
    public var orchestratorAuthority: String {
        "127.0.0.1:\(orchestratorPort)"
    }

    /// The `host:port` Ollama binds, the form `OLLAMA_HOST` takes for the engine itself.
    ///
    /// Public because a dependency check dials the same engine the specs launch, and
    /// deriving the address twice is how the two quietly disagree about a moved port.
    public var ollamaAuthority: String {
        "127.0.0.1:\(ollamaPort)"
    }
}
