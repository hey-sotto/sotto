// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

import SottoWorkspace
import Supervisor

/// Adds the Mac recognizer to the running supervisor's fleet when Mac transcription is
/// switched on, and takes it out again when it is switched off.
struct AppRecognizerSupervisor: RecognizerSupervising {
    let supervisor: Supervisor
    let configuration: @Sendable () -> ServiceConfiguration

    func startRecognizer() async -> Bool {
        await supervisor.reconfigure(
            specs: ServiceSpec.defaults(configuration: configuration(), macTranscription: true)
        )
        await supervisor.start(.recognizer)
        return await supervisor.state(of: .recognizer) == .running
    }

    func stopRecognizer() async {
        await supervisor.stop(.recognizer)
        LaunchdServiceRunner.removeAgentPlist(for: .recognizer)
        await supervisor.reconfigure(
            specs: ServiceSpec.defaults(configuration: configuration(), macTranscription: false)
        )
    }
}
