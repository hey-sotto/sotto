// SPDX-License-Identifier: AGPL-3.0-only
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
/// Text fields are "empty means unset": an empty relay is the default community relays.
/// There is no model setting here: the model is chosen in the Models pane.
public struct SottoSettings: Sendable, Equatable {
    /// Whether sotto registers itself as a login item.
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
    /// An explicit `OLLAMA_HOST` the orchestrator sends model requests to, empty to talk
    /// to native Ollama directly. A value routes it through a front such as an
    /// observability proxy that forwards to Ollama.
    public var ollamaHostOverride: String
    /// The API key presented to `ollamaHostOverride` (`SOTTO_OLLAMA_API_KEY`), empty when
    /// the front needs none.
    public var ollamaApiKey: String
    /// Whether model traffic goes through the proxy named by `ollamaHostOverride`. Off by
    /// default. Off keeps whatever was typed in the two proxy fields but applies none of it,
    /// so switching the proxy off and on again does not lose a URL or a key.
    public var routeThroughProxy: Bool
    /// Whether sotto runs Ollama itself rather than adopting an external instance. Off by
    /// default; on requires no other Ollama on the port (see `ServiceConfiguration`).
    public var manageModelEngine: Bool
    /// Whether the orchestrator dispatches tools (`SOTTO_TOOLS_ENABLED`). On by default;
    /// without it no tool is ever callable (each is listed to the model as unavailable)
    /// whatever the policy says.
    public var toolsEnabled: Bool
    /// The SearXNG instance behind `web_search` (`SOTTO_SEARXNG_URL`), empty for none.
    /// Without one the orchestrator withholds `web_search` from the model.
    public var searxngURL: String

    /// Creates a settings value. Every parameter defaults to the shipped posture.
    public init(
        startAtLogin: Bool = false,
        openWindowAtLaunch: Bool = true,
        orchestratorPort: Int = 8000,
        ollamaPort: Int = 11434,
        irohBindPort: Int = 0,
        relayURL: String = "",
        ollamaHostOverride: String = "",
        ollamaApiKey: String = "",
        routeThroughProxy: Bool = false,
        manageModelEngine: Bool = false,
        toolsEnabled: Bool = true,
        searxngURL: String = ""
    ) {
        self.startAtLogin = startAtLogin
        self.openWindowAtLaunch = openWindowAtLaunch
        self.orchestratorPort = orchestratorPort
        self.ollamaPort = ollamaPort
        self.irohBindPort = irohBindPort
        self.relayURL = relayURL
        self.ollamaHostOverride = ollamaHostOverride
        self.ollamaApiKey = ollamaApiKey
        self.routeThroughProxy = routeThroughProxy
        self.manageModelEngine = manageModelEngine
        self.toolsEnabled = toolsEnabled
        self.searxngURL = searxngURL
    }

    /// The half of these settings the supervisor launches services with.
    public var serviceConfiguration: ServiceConfiguration {
        // The proxy fields apply only while the proxy is on and the URL is usable. A
        // malformed value would reach the orchestrator as a broken `OLLAMA_HOST`.
        let clean = sanitized()
        let proxied = clean.routeThroughProxy && Self.proxyIssue(clean.ollamaHostOverride) == nil
        return ServiceConfiguration(
            orchestratorPort: orchestratorPort,
            ollamaPort: ollamaPort,
            irohBindPort: irohBindPort,
            relayURL: relayURL,
            ollamaHostOverride: proxied ? clean.ollamaHostOverride : "",
            ollamaApiKey: proxied ? clean.ollamaApiKey : "",
            manageModelEngine: manageModelEngine,
            toolsEnabled: toolsEnabled,
            searxngURL: searxngURL
        )
    }

    // MARK: - Linked launch toggles

    /// Sets "start at login", turning off the window preference that depends on it.
    ///
    /// - Parameter enabled: Whether sotto launches at login.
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
        clean.ollamaHostOverride = ollamaHostOverride.trimmingCharacters(in: .whitespacesAndNewlines)
        clean.ollamaApiKey = ollamaApiKey.trimmingCharacters(in: .whitespacesAndNewlines)
        clean.searxngURL = searxngURL.trimmingCharacters(in: .whitespacesAndNewlines)
        return clean
    }

    /// Everything wrong with these settings, in field order. Empty means saveable.
    ///
    /// Validation happens before the save rather than after the launch: a port the app
    /// cannot bind or a relay URL the sidecar cannot parse would otherwise surface as a
    /// service that fails to start minutes later, with the reason buried in a log.
    public var issues: [SettingsIssue] {
        let clean = sanitized()
        var issues: [SettingsIssue] = []
        issues.append(contentsOf: Self.portIssues(clean))
        if let issue = Self.relayIssue(clean.relayURL) {
            issues.append(issue)
        }
        if clean.routeThroughProxy, let issue = Self.proxyIssue(clean.ollamaHostOverride) {
            issues.append(issue)
        }
        if let issue = Self.searxngIssue(clean.searxngURL) {
            issues.append(issue)
        }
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
    /// The recognizer on 8001 and Kokoro on 8880 (config-and-secrets.md section 11, and the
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

    private static func searxngIssue(_ url: String) -> SettingsIssue? {
        guard !url.isEmpty else {
            return nil
        }
        guard let parsed = URL(string: url),
              let scheme = parsed.scheme?.lowercased(),
              scheme == "https" || scheme == "http",
              let host = parsed.host, !host.isEmpty
        else {
            return SettingsIssue(
                field: .searxngURL,
                message: "Enter a full SearXNG URL, for example http://127.0.0.1:8888."
            )
        }
        return nil
    }

    private static func proxyIssue(_ url: String) -> SettingsIssue? {
        guard let parsed = URL(string: url),
              let scheme = parsed.scheme?.lowercased(),
              scheme == "https" || scheme == "http",
              let host = parsed.host, !host.isEmpty
        else {
            return SettingsIssue(
                field: .ollamaHostOverride,
                message: "Enter the proxy's full URL, for example http://127.0.0.1:3000, or turn the proxy off."
            )
        }
        return nil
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
}

/// One editable settings field, so an issue can point at the control that owns it.
public enum SettingsField: String, Sendable, CaseIterable, Identifiable {
    case orchestratorPort
    case ollamaPort
    case irohBindPort
    case relayURL
    case ollamaHostOverride
    case ollamaApiKey
    case searxngURL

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
