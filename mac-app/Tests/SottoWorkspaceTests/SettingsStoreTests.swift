// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import Foundation
@testable import SottoWorkspace
import Testing

@Suite("Settings persistence")
struct SettingsStoreTests {
    /// A throwaway defaults database, so nothing here touches the real preferences.
    private func makeDefaults() -> UserDefaults {
        let suite = "sotto.settings.\(UUID().uuidString)"
        guard let defaults = UserDefaults(suiteName: suite) else {
            fatalError("could not open a test defaults suite")
        }
        defaults.removePersistentDomain(forName: suite)
        return defaults
    }

    @Test("an untouched install loads the shipped defaults")
    func emptyDefaultsLoadTheShippedValues() {
        let store = UserDefaultsSettingsStore(defaults: makeDefaults())

        let settings = store.load()

        // Not zeroes: `bool(forKey:)` and `integer(forKey:)` cannot tell absent from
        // false or 0, and "open the window at launch" ships on with port 8000.
        #expect(settings == SottoSettings())
        #expect(settings.openWindowAtLaunch)
        #expect(settings.orchestratorPort == 8000)
        #expect(store.loadToolDefaults().isEmpty)
    }

    @Test("every field survives a round trip")
    func settingsRoundTrip() {
        let defaults = makeDefaults()
        let store = UserDefaultsSettingsStore(defaults: defaults)
        let settings = SottoSettings(
            startAtLogin: true,
            openWindowAtLaunch: false,
            orchestratorPort: 8123,
            ollamaPort: 11500,
            irohBindPort: 41641,
            relayURL: "https://relay.example.com",
            fastModel: "gemma4:26b",
            qualityModel: "gemma4:31b-it-qat",
            ollamaHostOverride: "http://localhost:3000/api/proxy",
            ollamaApiKey: "oa-secret",
            manageModelEngine: true
        )

        store.save(settings)

        #expect(UserDefaultsSettingsStore(defaults: defaults).load() == settings)
    }

    @Test("the launch preferences keep the keys the app already wrote")
    func launchPreferencesKeepTheirLegacyKeys() {
        let defaults = makeDefaults()
        // What an install that predates this surface has on disk, written by the two
        // `@AppStorage` toggles. Renaming these keys would silently revert the choice.
        defaults.set(true, forKey: "startAtLogin")
        defaults.set(false, forKey: "openWindowAtLaunch")

        let settings = UserDefaultsSettingsStore(defaults: defaults).load()

        #expect(settings.startAtLogin)
        #expect(!settings.openWindowAtLaunch)
    }

    @Test("the tool defaults echo round trips")
    func toolDefaultsRoundTrip() {
        let defaults = makeDefaults()
        let store = UserDefaultsSettingsStore(defaults: defaults)

        store.saveToolDefaults(["send_sms": true, "place_call": false])

        let reloaded = UserDefaultsSettingsStore(defaults: defaults).loadToolDefaults()
        #expect(reloaded == ["send_sms": true, "place_call": false])
    }
}
