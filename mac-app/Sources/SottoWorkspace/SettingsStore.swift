// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import Foundation

/// Where the Settings surface's values live between launches.
///
/// A protocol rather than `UserDefaults` directly so the whole surface (loading,
/// validating, saving, the tool write-through) is driven in the unit gate without
/// touching the user's real preferences.
public protocol SettingsStore: Sendable {
    /// The persisted settings, or the shipped defaults for anything never written.
    func load() -> SottoSettings

    /// Persists settings. The caller has already validated and trimmed them.
    func save(_ settings: SottoSettings)
}

/// The real store, over `UserDefaults`.
///
/// The two launch preferences keep the exact keys the app's `@AppStorage` toggles used
/// before this surface existed, so an install that already set them keeps its choice
/// rather than silently reverting to the defaults.
///
/// Tool enablement is not kept here: the canonical enablement lives in the
/// orchestrator's `tool_policy` store and the Tools group reads it back from
/// `GET /v1/tools/policy` (`docs/specs/tools.md` section 4.4), so there is no local
/// echo to drift from what the phone set. An install that wrote the old `toolDefaults`
/// key simply leaves it unread.
///
/// `@unchecked Sendable` because `UserDefaults` is not marked `Sendable` in the SDK
/// while being documented as thread-safe; every access here is one of its own atomic
/// reads or writes.
public struct UserDefaultsSettingsStore: SettingsStore, @unchecked Sendable {
    private let defaults: UserDefaults

    /// Creates a store.
    ///
    /// - Parameter defaults: The defaults database. Defaults to the standard one.
    public init(defaults: UserDefaults = .standard) {
        self.defaults = defaults
    }

    public func load() -> SottoSettings {
        let fallback = SottoSettings()
        let override = defaults.string(forKey: Keys.ollamaHostOverride) ?? fallback.ollamaHostOverride
        return SottoSettings(
            startAtLogin: bool(Keys.startAtLogin, fallback.startAtLogin),
            openWindowAtLaunch: bool(Keys.openWindowAtLaunch, fallback.openWindowAtLaunch),
            orchestratorPort: int(Keys.orchestratorPort, fallback.orchestratorPort),
            ollamaPort: int(Keys.ollamaPort, fallback.ollamaPort),
            irohBindPort: int(Keys.irohBindPort, fallback.irohBindPort),
            relayURL: defaults.string(forKey: Keys.relayURL) ?? fallback.relayURL,
            ollamaHostOverride: override,
            ollamaApiKey: defaults.string(forKey: Keys.ollamaApiKey) ?? fallback.ollamaApiKey,
            // A configuration saved before the toggle existed keeps routing through the
            // proxy it already named.
            routeThroughProxy: bool(Keys.routeThroughProxy, !override.isEmpty),
            manageModelEngine: bool(Keys.manageModelEngine, fallback.manageModelEngine),
            toolsEnabled: bool(Keys.toolsEnabled, fallback.toolsEnabled),
            searxngURL: defaults.string(forKey: Keys.searxngURL) ?? fallback.searxngURL
        )
    }

    public func save(_ settings: SottoSettings) {
        defaults.set(settings.startAtLogin, forKey: Keys.startAtLogin)
        defaults.set(settings.openWindowAtLaunch, forKey: Keys.openWindowAtLaunch)
        defaults.set(settings.orchestratorPort, forKey: Keys.orchestratorPort)
        defaults.set(settings.ollamaPort, forKey: Keys.ollamaPort)
        defaults.set(settings.irohBindPort, forKey: Keys.irohBindPort)
        defaults.set(settings.relayURL, forKey: Keys.relayURL)
        defaults.set(settings.ollamaHostOverride, forKey: Keys.ollamaHostOverride)
        defaults.set(settings.ollamaApiKey, forKey: Keys.ollamaApiKey)
        defaults.set(settings.routeThroughProxy, forKey: Keys.routeThroughProxy)
        defaults.set(settings.manageModelEngine, forKey: Keys.manageModelEngine)
        defaults.set(settings.toolsEnabled, forKey: Keys.toolsEnabled)
        defaults.set(settings.searxngURL, forKey: Keys.searxngURL)
    }

    /// A stored flag, or the shipped default when the key was never written.
    ///
    /// `bool(forKey:)` cannot tell "false" from "absent", and the difference matters:
    /// "open the window at launch" ships on.
    private func bool(_ key: String, _ fallback: Bool) -> Bool {
        defaults.object(forKey: key) as? Bool ?? fallback
    }

    /// A stored port, or the shipped default when the key was never written.
    private func int(_ key: String, _ fallback: Int) -> Int {
        defaults.object(forKey: key) as? Int ?? fallback
    }

    /// The defaults keys. The first two predate this surface and must not change.
    enum Keys {
        static let startAtLogin = "startAtLogin"
        static let openWindowAtLaunch = "openWindowAtLaunch"
        static let orchestratorPort = "orchestratorPort"
        static let ollamaPort = "ollamaPort"
        static let irohBindPort = "irohBindPort"
        static let relayURL = "relayURL"
        static let ollamaHostOverride = "ollamaHostOverride"
        static let ollamaApiKey = "ollamaApiKey"
        static let routeThroughProxy = "routeThroughProxy"
        static let manageModelEngine = "manageModelEngine"
        static let toolsEnabled = "toolsEnabled"
        static let searxngURL = "searxngURL"
    }
}
