// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import Foundation
import Supervisor

/// Everything the Settings surface owns, as one value.
///
/// The knobs are the ones with a published contract in
/// `docs/specs/config-and-secrets.md` section 4 plus the two launch preferences the app
/// itself honors. A field that no service reads would be a switch that does nothing, so
/// the surface deliberately stops here rather than mirroring the whole `.env`.
///
/// Text fields are "empty means unset": an empty relay is the default community relays
/// and an empty model tag leaves the orchestrator's own configured tag alone (the
/// deployment's real `-mlx` tags, which the app must not overwrite with a guess).
public struct SottoSettings: Sendable, Equatable {
    /// Whether Sotto registers itself as a login item.
    public var startAtLogin: Bool
    /// Whether the workspace window opens at launch.
    public var openWindowAtLaunch: Bool
    /// Loopback port the orchestrator binds (`SOTTO_ORCH_PORT`).
    public var orchestratorPort: Int
    /// Loopback port native Ollama serves on (`OLLAMA_HOST`).
    public var ollamaPort: Int
    /// UDP port the sidecar binds for QUIC (`SOTTO_IROH_BIND_PORT`), 0 for ephemeral.
    public var irohBindPort: Int
    /// The iroh relay URL (`SOTTO_IROH_RELAY_URL`), empty for the default relays.
    public var relayURL: String
    /// The fast-tier model tag (`SOTTO_MODEL_FAST`), empty to leave it unset.
    public var fastModel: String
    /// The quality-tier model tag (`SOTTO_MODEL_QUALITY`), empty to leave it unset.
    public var qualityModel: String
    /// An explicit `OLLAMA_HOST` the orchestrator sends model requests to, empty to talk
    /// to native Ollama directly. A value routes it through a front such as an
    /// observability proxy that forwards to Ollama.
    public var ollamaHostOverride: String
    /// The API key presented to `ollamaHostOverride` (`SOTTO_OLLAMA_API_KEY`), empty when
    /// the front needs none.
    public var ollamaApiKey: String
    /// Whether Sotto runs Ollama itself rather than adopting an external instance. Off by
    /// default; on requires no other Ollama on the port (see `ServiceConfiguration`).
    public var manageModelEngine: Bool

    /// Creates a settings value. Every parameter defaults to the shipped posture.
    public init(
        startAtLogin: Bool = false,
        openWindowAtLaunch: Bool = true,
        orchestratorPort: Int = 8000,
        ollamaPort: Int = 11434,
        irohBindPort: Int = 0,
        relayURL: String = "",
        fastModel: String = "",
        qualityModel: String = "",
        ollamaHostOverride: String = "",
        ollamaApiKey: String = "",
        manageModelEngine: Bool = false
    ) {
        self.startAtLogin = startAtLogin
        self.openWindowAtLaunch = openWindowAtLaunch
        self.orchestratorPort = orchestratorPort
        self.ollamaPort = ollamaPort
        self.irohBindPort = irohBindPort
        self.relayURL = relayURL
        self.fastModel = fastModel
        self.qualityModel = qualityModel
        self.ollamaHostOverride = ollamaHostOverride
        self.ollamaApiKey = ollamaApiKey
        self.manageModelEngine = manageModelEngine
    }

    /// The half of these settings the supervisor launches services with.
    public var serviceConfiguration: ServiceConfiguration {
        ServiceConfiguration(
            orchestratorPort: orchestratorPort,
            ollamaPort: ollamaPort,
            irohBindPort: irohBindPort,
            relayURL: relayURL,
            fastModel: fastModel,
            qualityModel: qualityModel,
            ollamaHostOverride: ollamaHostOverride,
            ollamaApiKey: ollamaApiKey,
            manageModelEngine: manageModelEngine
        )
    }

    // MARK: - Linked launch toggles

    /// Sets "start at login", turning off the window preference that depends on it.
    ///
    /// - Parameter enabled: Whether Sotto launches at login.
    public mutating func setStartAtLogin(_ enabled: Bool) {
        startAtLogin = enabled
        if !enabled {
            openWindowAtLaunch = false
        }
    }

    /// Sets "open the window at launch", turning on the login item it depends on.
    ///
    /// - Parameter enabled: Whether the workspace window opens at launch.
    public mutating func setOpenWindowAtLaunch(_ enabled: Bool) {
        openWindowAtLaunch = enabled
        if enabled {
            startAtLogin = true
        }
    }

    // MARK: - Validation

    /// The settings with every text field trimmed, which is how they are persisted.
    public func sanitized() -> SottoSettings {
        var clean = self
        clean.relayURL = relayURL.trimmingCharacters(in: .whitespacesAndNewlines)
        clean.fastModel = fastModel.trimmingCharacters(in: .whitespacesAndNewlines)
        clean.qualityModel = qualityModel.trimmingCharacters(in: .whitespacesAndNewlines)
        clean.ollamaHostOverride = ollamaHostOverride.trimmingCharacters(in: .whitespacesAndNewlines)
        clean.ollamaApiKey = ollamaApiKey.trimmingCharacters(in: .whitespacesAndNewlines)
        return clean
    }

    /// Everything wrong with these settings, in field order. Empty means saveable.
    ///
    /// Validation happens before the save rather than after the launch: a port the app
    /// cannot bind or a tag the backend cannot pull would otherwise surface as a service
    /// that fails to start minutes later, with the reason buried in a log.
    public var issues: [SettingsIssue] {
        let clean = sanitized()
        var issues: [SettingsIssue] = []
        issues.append(contentsOf: Self.portIssues(clean))
        if let issue = Self.relayIssue(clean.relayURL) {
            issues.append(issue)
        }
        issues.append(contentsOf: Self.modelIssues(clean))
        return issues
    }

    /// Whether these settings can be saved.
    public var isValid: Bool {
        issues.isEmpty
    }

    /// The issue on one field, or nil when the field is fine.
    ///
    /// - Parameter field: The field to look up.
    public func issue(for field: SettingsField) -> SettingsIssue? {
        issues.first { $0.field == field }
    }

    /// The range a user-space process can bind. Under 1024 needs root, which the app
    /// does not have and must never ask for.
    private static let bindablePorts = 1024 ... 65535

    /// Ports the appliance already spends on services with no knob of their own:
    /// Parakeet on 8001 and Kokoro on 8880 (config-and-secrets.md section 11, and the
    /// orchestrator's own `SOTTO_TTS_HOST`). Handing one of these to a configurable
    /// service breaks whichever of the two loses the race to bind.
    private static let reservedPorts: Set<Int> = [8001, 8880]

    private static func portIssues(_ settings: SottoSettings) -> [SettingsIssue] {
        var issues: [SettingsIssue] = []
        for (field, port) in [
            (SettingsField.orchestratorPort, settings.orchestratorPort),
            (SettingsField.ollamaPort, settings.ollamaPort),
        ] {
            if !bindablePorts.contains(port) {
                issues.append(SettingsIssue(field: field, message: "Use a port between 1024 and 65535."))
            } else if reservedPorts.contains(port) {
                issues.append(SettingsIssue(
                    field: field,
                    message: "That port belongs to the speech services. Pick another."
                ))
            }
        }
        // 0 is the documented ephemeral bind, which is the default posture.
        if settings.irohBindPort != 0, !bindablePorts.contains(settings.irohBindPort) {
            issues.append(SettingsIssue(
                field: .irohBindPort,
                message: "Use 0 for any free port, or a port between 1024 and 65535."
            ))
        }
        if settings.ollamaPort == settings.orchestratorPort {
            issues.append(SettingsIssue(
                field: .ollamaPort,
                message: "The model engine and the orchestrator cannot share a port."
            ))
        }
        return issues
    }

    private static func relayIssue(_ relay: String) -> SettingsIssue? {
        guard !relay.isEmpty else {
            return nil
        }
        guard let url = URL(string: relay),
              let scheme = url.scheme?.lowercased(),
              scheme == "https" || scheme == "http",
              let host = url.host, !host.isEmpty
        else {
            return SettingsIssue(
                field: .relayURL,
                message: "Enter a full relay URL, for example https://relay.example.com."
            )
        }
        return nil
    }

    private static func modelIssues(_ settings: SottoSettings) -> [SettingsIssue] {
        [
            (SettingsField.fastModel, settings.fastModel),
            (SettingsField.qualityModel, settings.qualityModel),
        ].compactMap { field, tag in
            guard !tag.isEmpty, tag.rangeOfCharacter(from: .whitespacesAndNewlines) != nil else {
                return nil
            }
            return SettingsIssue(field: field, message: "A model tag has no spaces, for example gemma4:26b.")
        }
    }
}

/// One editable settings field, so an issue can point at the control that owns it.
public enum SettingsField: String, Sendable, CaseIterable, Identifiable {
    case orchestratorPort
    case ollamaPort
    case irohBindPort
    case relayURL
    case fastModel
    case qualityModel
    case ollamaHostOverride
    case ollamaApiKey

    public var id: String {
        rawValue
    }
}

/// One thing wrong with the settings, in words safe to show under a field.
public struct SettingsIssue: Sendable, Equatable, Identifiable {
    /// The field the issue belongs to.
    public let field: SettingsField
    /// What is wrong, and what to do about it.
    public let message: String

    /// Creates an issue.
    public init(field: SettingsField, message: String) {
        self.field = field
        self.message = message
    }

    public var id: String {
        "\(field.rawValue):\(message)"
    }
}
