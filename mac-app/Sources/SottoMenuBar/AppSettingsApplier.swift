// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

import ServiceManagement
import SottoWorkspace
import Supervisor

/// What a settings save does to the running appliance.
///
/// The two effects a settings form cannot express as a stored value: handing the
/// supervisor the launch specs the new ports and relay describe, and
/// registering the login item. It holds the supervisor actor rather than the main-actor
/// model that mirrors it, because reconfiguring is the actor's own business.
struct AppSettingsApplier: SettingsApplier {
    let supervisor: Supervisor
    /// Whether Mac transcription is on, so a save keeps its service in the fleet.
    let macTranscription: @Sendable () -> Bool

    func apply(_ configuration: ServiceConfiguration) async {
        await supervisor.reconfigure(
            specs: ServiceSpec.defaults(configuration: configuration, macTranscription: macTranscription())
        )
    }

    /// Registers or unregisters sotto as a login item.
    ///
    /// Registration needs a properly located and signed app bundle, so it can fail
    /// during local development; the failure is thrown rather than logged, so Settings
    /// can say so instead of leaving a switch that silently did nothing.
    func setLoginItem(enabled: Bool) async throws {
        if enabled, SMAppService.mainApp.status != .enabled {
            try SMAppService.mainApp.register()
        } else if !enabled, SMAppService.mainApp.status == .enabled {
            // Unregistration is the async one of the pair (it waits on launchd).
            try await SMAppService.mainApp.unregister()
        }
    }
}
