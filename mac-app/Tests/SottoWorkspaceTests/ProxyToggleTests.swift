// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import Foundation
@testable import SottoWorkspace
import Testing

@Suite("Model proxy toggle")
struct ProxyToggleSettingsTests {
    private func makeDefaults() -> UserDefaults {
        let suite = "sotto.proxy.\(UUID().uuidString)"
        guard let defaults = UserDefaults(suiteName: suite) else {
            fatalError("could not open a test defaults suite")
        }
        defaults.removePersistentDomain(forName: suite)
        return defaults
    }

    @Test("the proxy is off by default")
    func offByDefault() {
        #expect(SottoSettings().routeThroughProxy == false)
    }

    @Test("off keeps the typed values but does not apply them")
    func offDoesNotApply() {
        var settings = SottoSettings(ollamaHostOverride: "http://127.0.0.1:3000/api/proxy", ollamaApiKey: "k")
        settings.routeThroughProxy = false

        let configuration = settings.serviceConfiguration

        #expect(configuration.ollamaHostOverride.isEmpty)
        #expect(configuration.ollamaApiKey.isEmpty)
        #expect(settings.ollamaHostOverride == "http://127.0.0.1:3000/api/proxy")
        #expect(settings.ollamaApiKey == "k")
    }

    @Test("on applies both values, trimmed")
    func onApplies() {
        let settings = SottoSettings(
            ollamaHostOverride: " http://127.0.0.1:3000/api/proxy ", ollamaApiKey: " k ",
            routeThroughProxy: true
        )
        let configuration = settings.serviceConfiguration
        #expect(configuration.ollamaHostOverride == "http://127.0.0.1:3000/api/proxy")
        #expect(configuration.ollamaApiKey == "k")
    }

    @Test("on with a malformed URL applies nothing rather than a broken OLLAMA_HOST")
    func malformedNotApplied() {
        let settings = SottoSettings(
            ollamaHostOverride: "proxy.local", ollamaApiKey: "k", routeThroughProxy: true
        )
        #expect(settings.serviceConfiguration.ollamaHostOverride.isEmpty)
        #expect(settings.serviceConfiguration.ollamaApiKey.isEmpty)
        #expect(settings.issue(for: .ollamaHostOverride) != nil)
    }

    @Test("on with no URL is an issue; off with a malformed URL is not")
    func validationOnlyWhenOn() {
        var settings = SottoSettings(routeThroughProxy: true)
        #expect(settings.issue(for: .ollamaHostOverride) != nil)
        settings.ollamaHostOverride = "http://127.0.0.1:3000"
        #expect(settings.issue(for: .ollamaHostOverride) == nil)
        settings.routeThroughProxy = false
        settings.ollamaHostOverride = "garbage"
        #expect(settings.issue(for: .ollamaHostOverride) == nil)
    }

    @Test("the flag survives a round trip")
    func roundTrip() {
        let defaults = makeDefaults()
        let store = UserDefaultsSettingsStore(defaults: defaults)
        var settings = SottoSettings(ollamaHostOverride: "http://127.0.0.1:3000", routeThroughProxy: true)
        store.save(settings)
        #expect(store.load().routeThroughProxy)
        settings.routeThroughProxy = false
        store.save(settings)
        #expect(store.load().routeThroughProxy == false)
        #expect(store.load().ollamaHostOverride == "http://127.0.0.1:3000")
    }

    @Test("a setting saved before the flag existed keeps routing through its proxy")
    func olderConfigMigrates() {
        let defaults = makeDefaults()
        defaults.set("http://127.0.0.1:3000", forKey: UserDefaultsSettingsStore.Keys.ollamaHostOverride)
        #expect(UserDefaultsSettingsStore(defaults: defaults).load().routeThroughProxy)

        let fresh = makeDefaults()
        #expect(UserDefaultsSettingsStore(defaults: fresh).load().routeThroughProxy == false)
    }
}

@MainActor
@Suite("Model proxy toggle model")
struct ProxyToggleModelTests {
    @Test("setting the toggle marks the draft dirty and a save applies the proxy")
    func toggleAppliesOnSave() async {
        let store = FakeSettingsStore()
        let applier = FakeSettingsApplier()
        let model = SettingsModel(store: store, applier: applier)

        model.setRouteThroughProxy(true)
        model.draft.ollamaHostOverride = "http://127.0.0.1:3000"
        #expect(model.isDirty)
        await model.save()

        #expect(store.saved?.routeThroughProxy == true)
        #expect(applier.configurations.last?.ollamaHostOverride == "http://127.0.0.1:3000")
    }

    @Test("turning it off keeps the typed values and applies none of them")
    func offKeepsValues() async {
        let store = FakeSettingsStore(settings: SottoSettings(
            ollamaHostOverride: "http://127.0.0.1:3000", ollamaApiKey: "k", routeThroughProxy: true
        ))
        let applier = FakeSettingsApplier()
        let model = SettingsModel(store: store, applier: applier)

        model.setRouteThroughProxy(false)
        await model.save()

        #expect(store.saved?.ollamaHostOverride == "http://127.0.0.1:3000")
        #expect(store.saved?.ollamaApiKey == "k")
        #expect(applier.configurations.last?.ollamaHostOverride.isEmpty == true)
    }

    @Test("first run saves only the proxy fields, not an unrelated half-typed edit")
    func firstRunSavesOnlyProxy() async {
        let store = FakeSettingsStore()
        let model = SettingsModel(store: store, applier: FakeSettingsApplier())
        model.draft.orchestratorPort = 42
        model.setRouteThroughProxy(true)
        model.draft.ollamaHostOverride = "http://127.0.0.1:3000"
        model.draft.ollamaApiKey = "k"

        await model.saveProxyPreferences()

        #expect(store.saved?.routeThroughProxy == true)
        #expect(store.saved?.ollamaHostOverride == "http://127.0.0.1:3000")
        #expect(store.saved?.ollamaApiKey == "k")
        #expect(store.saved?.orchestratorPort == 8000)
    }

    @Test("first run never saves a malformed proxy URL while the switch is on")
    func firstRunRefusesMalformedProxy() async {
        let store = FakeSettingsStore()
        let model = SettingsModel(store: store, applier: FakeSettingsApplier())
        model.setRouteThroughProxy(true)
        model.draft.ollamaHostOverride = "127.0.0.1:3000"

        await model.saveProxyPreferences()

        #expect(store.saved == nil)
        #expect(model.proxyBlockingIssue != nil)
        // What was typed stays in the draft, so the operator can fix it.
        #expect(model.draft.ollamaHostOverride == "127.0.0.1:3000")
    }

    @Test("no URL with the switch on blocks too, and the switch off does not")
    func blockingIssueOnlyWhenOn() {
        let model = SettingsModel(store: FakeSettingsStore(), applier: FakeSettingsApplier())
        model.draft.ollamaHostOverride = "not a url"
        #expect(model.proxyBlockingIssue == nil)

        model.setRouteThroughProxy(true)
        #expect(model.proxyBlockingIssue != nil)

        model.draft.ollamaHostOverride = "https://proxy.example.test:3000"
        #expect(model.proxyBlockingIssue == nil)
    }
}
