// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import Foundation

/// The operator-configurable half of the fleet's launch specs.
///
/// Everything here has a documented contract in `docs/specs/config-and-secrets.md`
/// section 4, and nothing else is configurable: a knob whose consuming service has no
/// published environment variable would be a setting that silently does nothing. That
/// is why the optional speech services (Parakeet, Kokoro) carry no port here; they are
/// not in the default fleet and their bind contract is not a published one.
///
/// The empty string means "unset", not "set to empty". An unset model tag or relay URL
/// leaves the variable out of the spec entirely so the service keeps its own default
/// (the deployment's real `-mlx` tags, the n0 community relays), rather than being
/// pinned to whatever the app happened to guess.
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
    /// Tag for the everyday low-latency tier (`SOTTO_MODEL_FAST`). Empty leaves the
    /// orchestrator's own configured tag alone.
    public var fastModel: String
    /// Tag for the quality tier (`SOTTO_MODEL_QUALITY`). Empty leaves the
    /// orchestrator's own configured tag alone.
    public var qualityModel: String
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

    /// Creates a configuration. Every parameter defaults to the native posture.
    ///
    /// - Parameters:
    ///   - orchestratorPort: The orchestrator's loopback port.
    ///   - ollamaPort: Native Ollama's port.
    ///   - irohBindPort: The sidecar's QUIC bind port, 0 for ephemeral.
    ///   - relayURL: The iroh relay URL, empty for the default relays.
    ///   - fastModel: The fast-tier tag, empty to leave it unset.
    ///   - qualityModel: The quality-tier tag, empty to leave it unset.
    ///   - ollamaHostOverride: An explicit `OLLAMA_HOST` for the orchestrator, empty
    ///     to talk to native Ollama directly.
    ///   - ollamaApiKey: The API key for the override front, empty when none.
    public init(
        orchestratorPort: Int = 8000,
        ollamaPort: Int = 11434,
        irohBindPort: Int = 0,
        relayURL: String = "",
        fastModel: String = "",
        qualityModel: String = "",
        ollamaHostOverride: String = "",
        ollamaApiKey: String = ""
    ) {
        self.orchestratorPort = orchestratorPort
        self.ollamaPort = ollamaPort
        self.irohBindPort = irohBindPort
        self.relayURL = relayURL
        self.fastModel = fastModel
        self.qualityModel = qualityModel
        self.ollamaHostOverride = ollamaHostOverride
        self.ollamaApiKey = ollamaApiKey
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
        fastModel = try values.decodeIfPresent(String.self, forKey: .fastModel) ?? fallback.fastModel
        qualityModel = try values.decodeIfPresent(String.self, forKey: .qualityModel) ?? fallback.qualityModel
        ollamaHostOverride = try values.decodeIfPresent(String.self, forKey: .ollamaHostOverride)
            ?? fallback.ollamaHostOverride
        ollamaApiKey = try values.decodeIfPresent(String.self, forKey: .ollamaApiKey) ?? fallback.ollamaApiKey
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
