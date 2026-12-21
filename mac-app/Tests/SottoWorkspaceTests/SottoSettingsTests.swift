// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

import Foundation
@testable import SottoWorkspace
import Supervisor
import Testing

@Suite("Settings values")
struct SottoSettingsTests {
    // MARK: - Defaults

    @Test("the defaults are the native posture, and they validate")
    func defaultsAreTheNativePosture() {
        let settings = SottoSettings()

        #expect(settings.orchestratorPort == 8000)
        #expect(settings.ollamaPort == 11434)
        #expect(settings.irohBindPort == 0)
        #expect(settings.relayURL.isEmpty)
        #expect(settings.openWindowAtLaunch)
        #expect(!settings.startAtLogin)
        #expect(settings.issues.isEmpty)
        #expect(settings.isValid)
    }

    @Test("the defaults map onto the fleet's own default configuration")
    func defaultsMapOntoTheDefaultConfiguration() {
        // Opening Settings and saving nothing must not change how a service launches.
        #expect(SottoSettings().serviceConfiguration == ServiceConfiguration.defaults)
    }

    @Test("the configurable fields reach the launch specs")
    func editsReachTheConfiguration() {
        var settings = SottoSettings()
        settings.orchestratorPort = 8123
        settings.ollamaPort = 11500
        settings.irohBindPort = 41641
        settings.relayURL = "https://relay.example.com"
        settings.ollamaHostOverride = "http://localhost:3000/api/proxy"
        settings.ollamaApiKey = "oa-secret"
        settings.routeThroughProxy = true
        settings.toolsEnabled = false
        settings.searxngURL = "http://127.0.0.1:8888"

        let configuration = settings.serviceConfiguration

        #expect(configuration.orchestratorPort == 8123)
        #expect(configuration.ollamaPort == 11500)
        #expect(configuration.irohBindPort == 41641)
        #expect(configuration.relayURL == "https://relay.example.com")
        #expect(configuration.ollamaHostOverride == "http://localhost:3000/api/proxy")
        #expect(configuration.ollamaApiKey == "oa-secret")
        #expect(!configuration.toolsEnabled)
        #expect(configuration.searxngURL == "http://127.0.0.1:8888")
    }

    @Test("tools ship on with no search backend, and an empty search URL is fine")
    func toolDefaults() {
        let settings = SottoSettings()

        #expect(settings.toolsEnabled)
        #expect(settings.searxngURL.isEmpty)
        #expect(settings.issue(for: .searxngURL) == nil)
    }

    @Test("a search URL that is not a full http URL is rejected, and surrounding spaces are not")
    func searxngURLValidation() {
        var settings = SottoSettings()
        settings.searxngURL = "searx.local"
        #expect(settings.issue(for: .searxngURL) != nil)

        settings.searxngURL = "  http://127.0.0.1:8888  "
        #expect(settings.issue(for: .searxngURL) == nil)
        #expect(settings.sanitized().searxngURL == "http://127.0.0.1:8888")
    }

    // MARK: - Validation

    @Test("a port outside the user-bindable range is rejected", arguments: [0, 80, 1023, 65536, -1])
    func portsMustBeUserBindable(_ port: Int) {
        var settings = SottoSettings()
        settings.orchestratorPort = port

        // Under 1024 needs root, which the app does not have, so a service would fail
        // to bind with a permission error rather than a message the operator can read.
        #expect(settings.issues.map(\.field) == [.orchestratorPort])
        #expect(!settings.isValid)
    }

    @Test("the sidecar's bind port also accepts 0, which means ephemeral")
    func bindPortAcceptsEphemeral() {
        var settings = SottoSettings()
        settings.irohBindPort = 0
        #expect(settings.issues.isEmpty)

        settings.irohBindPort = 41641
        #expect(settings.issues.isEmpty)

        settings.irohBindPort = 80
        #expect(settings.issues.map(\.field) == [.irohBindPort])
    }

    @Test("two services cannot be pointed at the same port")
    func portsMustNotCollide() {
        var settings = SottoSettings()
        settings.ollamaPort = settings.orchestratorPort

        let issues = settings.issues
        #expect(issues.contains { $0.field == .ollamaPort })
        #expect(!settings.isValid)
    }

    @Test("a port already spoken for by a fixed service is rejected", arguments: [8001, 8880])
    func portsCannotCollideWithTheSpeechServices(_ port: Int) {
        var settings = SottoSettings()
        settings.orchestratorPort = port

        // The recognizer and Kokoro bind fixed ports (config-and-secrets.md section 11) and
        // the orchestrator dials 8880 for TTS, so handing either away silently breaks
        // whichever one loses the race to bind.
        #expect(settings.issues.map(\.field) == [.orchestratorPort])
    }

    @Test("a relay must be an absolute http or https URL, or empty")
    func relayURLIsValidated() {
        var settings = SottoSettings()

        settings.relayURL = "relay.example.com"
        #expect(settings.issues.map(\.field) == [.relayURL])

        settings.relayURL = "wss://relay.example.com"
        #expect(settings.issues.map(\.field) == [.relayURL])

        settings.relayURL = "https://relay.example.com"
        #expect(settings.issues.isEmpty)

        // Empty is the documented "use the default community relays", not an error.
        settings.relayURL = ""
        #expect(settings.issues.isEmpty)
    }

    @Test("settings have no model fields")
    func noModelFields() {
        #expect(!SettingsField.allCases.map(\.rawValue).contains {
            $0.lowercased().contains("model") && $0 != "ollamaHostOverride"
        })
    }

    @Test("every issue names the field it belongs to and says what is wrong")
    func issuesCarryAReadableMessage() {
        var settings = SottoSettings()
        settings.orchestratorPort = 42
        settings.relayURL = "nope"

        let issues = settings.issues
        #expect(Set(issues.map(\.field)) == [.orchestratorPort, .relayURL])
        #expect(issues.allSatisfy { !$0.message.isEmpty })
        #expect(settings.issue(for: .orchestratorPort) != nil)
        #expect(settings.issue(for: .ollamaPort) == nil)
    }

    // MARK: - Sanitizing

    @Test("saving trims the surrounding whitespace a text field collects")
    func sanitizeTrimsText() {
        var settings = SottoSettings()
        settings.relayURL = "  https://relay.example.com  "
        settings.ollamaApiKey = "   "

        let clean = settings.sanitized()

        #expect(clean.relayURL == "https://relay.example.com")
        // Whitespace only is how a field reads when the operator cleared it.
        #expect(clean.ollamaApiKey.isEmpty)
    }

    // MARK: - Linked launch toggles

    @Test("opening the window at launch requires launching at login")
    func launchTogglesStayConsistent() {
        var settings = SottoSettings(startAtLogin: false, openWindowAtLaunch: false)

        settings.setOpenWindowAtLaunch(true)
        #expect(settings.startAtLogin)
        #expect(settings.openWindowAtLaunch)

        // Turning login off cannot leave "open the window at launch" on, since there is
        // no launch to open it at.
        settings.setStartAtLogin(false)
        #expect(!settings.openWindowAtLaunch)
    }
}
