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

    /// The global tool enablement the Mac last wrote, by tool name.
    func loadToolDefaults() -> [String: Bool]

    /// Persists the global tool enablement echo.
    func saveToolDefaults(_ defaults: [String: Bool])
}

/// The real store, over `UserDefaults`.
///
/// The two launch preferences keep the exact keys the app's `@AppStorage` toggles used
/// before this surface existed, so an install that already set them keeps its choice
/// rather than silently reverting to the defaults.
///
/// The tool defaults are an echo, not a mirror: the canonical enablement lives in the
/// orchestrator's `tool_policy` store and there is no read route for it yet
/// (`docs/specs/tools.md` section 4.2, the interim binding), so what is kept here is
/// what this Mac last wrote successfully.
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
        return SottoSettings(
            startAtLogin: bool(Keys.startAtLogin, fallback.startAtLogin),
            openWindowAtLaunch: bool(Keys.openWindowAtLaunch, fallback.openWindowAtLaunch),
            orchestratorPort: int(Keys.orchestratorPort, fallback.orchestratorPort),
            ollamaPort: int(Keys.ollamaPort, fallback.ollamaPort),
            irohBindPort: int(Keys.irohBindPort, fallback.irohBindPort),
            relayURL: defaults.string(forKey: Keys.relayURL) ?? fallback.relayURL,
            fastModel: defaults.string(forKey: Keys.fastModel) ?? fallback.fastModel,
            qualityModel: defaults.string(forKey: Keys.qualityModel) ?? fallback.qualityModel,
            ollamaHostOverride: defaults.string(forKey: Keys.ollamaHostOverride) ?? fallback.ollamaHostOverride,
            ollamaApiKey: defaults.string(forKey: Keys.ollamaApiKey) ?? fallback.ollamaApiKey,
            manageModelEngine: bool(Keys.manageModelEngine, fallback.manageModelEngine)
        )
    }

    public func save(_ settings: SottoSettings) {
        defaults.set(settings.startAtLogin, forKey: Keys.startAtLogin)
        defaults.set(settings.openWindowAtLaunch, forKey: Keys.openWindowAtLaunch)
        defaults.set(settings.orchestratorPort, forKey: Keys.orchestratorPort)
        defaults.set(settings.ollamaPort, forKey: Keys.ollamaPort)
        defaults.set(settings.irohBindPort, forKey: Keys.irohBindPort)
        defaults.set(settings.relayURL, forKey: Keys.relayURL)
        defaults.set(settings.fastModel, forKey: Keys.fastModel)
        defaults.set(settings.qualityModel, forKey: Keys.qualityModel)
        defaults.set(settings.ollamaHostOverride, forKey: Keys.ollamaHostOverride)
        defaults.set(settings.ollamaApiKey, forKey: Keys.ollamaApiKey)
        defaults.set(settings.manageModelEngine, forKey: Keys.manageModelEngine)
    }

    public func loadToolDefaults() -> [String: Bool] {
        defaults.dictionary(forKey: Keys.toolDefaults) as? [String: Bool] ?? [:]
    }

    public func saveToolDefaults(_ toolDefaults: [String: Bool]) {
        defaults.set(toolDefaults, forKey: Keys.toolDefaults)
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
        static let fastModel = "fastModel"
        static let qualityModel = "qualityModel"
        static let ollamaHostOverride = "ollamaHostOverride"
        static let ollamaApiKey = "ollamaApiKey"
        static let manageModelEngine = "manageModelEngine"
        static let toolDefaults = "toolDefaults"
    }
}
