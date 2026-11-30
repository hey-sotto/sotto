// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import SottoWorkspace
import Supervisor
import SwiftUI

/// A main-actor view model that mirrors the `Supervisor` actor's state for SwiftUI.
///
/// The supervisor is an actor, so the menu cannot read its state synchronously. This
/// model holds a published snapshot the menu renders against, drives start/stop
/// through async hops onto the actor, and runs the monitor loop that periodically
/// calls `checkHealth()` so crashed services are actually restarted at runtime.
@MainActor
final class SupervisorModel: ObservableObject {
    /// The services to render, in menu order.
    @Published private(set) var services: [ManagedService]

    /// The latest known state per service.
    @Published private(set) var states: [ManagedService: ServiceState]

    /// The latest known process telemetry per service.
    @Published private(set) var telemetry: [ManagedService: ServiceTelemetry]

    /// Services running as adopted external instances (managed outside Sotto), so the
    /// UI can say so rather than leaving their blank telemetry unexplained (issue #380).
    @Published private(set) var external: Set<ManagedService>

    /// How the model engine compares with the version Sotto is tested with, from the last
    /// snapshot. Nil until read, and nil when no engine reader was supplied.
    @Published private(set) var engineStatus: EngineStatus?

    private let supervisor: Supervisor
    private let engine: EngineStatusModel?
    private let monitorInterval: Duration
    private var monitor: Task<Void, Never>?

    /// Creates a model over a supervisor.
    ///
    /// - Parameters:
    ///   - supervisor: The supervisor to drive. Defaults to the native default.
    ///   - monitorInterval: How often the monitor loop re-checks health. Defaults to
    ///     5 seconds.
    ///   - engine: Reads the model engine against the pinned version. Nil skips the check.
    ///   - autostartMonitor: Whether to begin monitoring immediately. Defaults to
    ///     true; pass false for previews or tests.
    init(
        supervisor: Supervisor = Supervisor(),
        monitorInterval: Duration = .seconds(5),
        engine: EngineStatusModel? = nil,
        autostartMonitor: Bool = true
    ) {
        self.supervisor = supervisor
        self.engine = engine
        self.monitorInterval = monitorInterval
        services = ServiceSpec.defaults.map(\.service)
        states = [:]
        telemetry = [:]
        external = []
        if autostartMonitor {
            startMonitoring()
        }
    }

    deinit {
        monitor?.cancel()
    }

    /// The current state of a service from the last snapshot.
    ///
    /// - Parameter service: The service to query.
    func state(of service: ManagedService) -> ServiceState {
        states[service] ?? .stopped
    }

    /// The current telemetry of a service from the last snapshot.
    ///
    /// - Parameter service: The service to query.
    func telemetry(of service: ManagedService) -> ServiceTelemetry {
        telemetry[service] ?? ServiceTelemetry()
    }

    /// Whether a service is an adopted external instance, from the last snapshot.
    ///
    /// - Parameter service: The service to query.
    func isExternal(of service: ManagedService) -> Bool {
        external.contains(service)
    }

    /// The engine comparison to show on one service's row: Ollama's only.
    ///
    /// - Parameter service: The service to query.
    func engineStatus(of service: ManagedService) -> EngineStatus? {
        service == .ollama ? engineStatus : nil
    }

    /// The aggregate fleet health from the last snapshot, for the menu-bar icon.
    var health: SupervisorHealth {
        SupervisorHealth.summarize(services.map { states[$0] ?? .stopped })
    }

    /// Starts one service, then refreshes the snapshot.
    ///
    /// - Parameter service: The service to start.
    func start(_ service: ManagedService) async {
        await supervisor.start(service)
        await refresh()
    }

    /// Stops one service, then refreshes the snapshot.
    ///
    /// - Parameter service: The service to stop.
    func stop(_ service: ManagedService) async {
        await supervisor.stop(service)
        await refresh()
    }

    /// Restarts one service, then refreshes the snapshot.
    ///
    /// - Parameter service: The service to restart.
    func restart(_ service: ManagedService) async {
        await supervisor.restart(service)
        await refresh()
    }

    /// Pulls a fresh state and telemetry snapshot (and the managed service list) from the
    /// supervisor.
    func refresh() async {
        let managed = await supervisor.services
        var snapshot: [ManagedService: ServiceState] = [:]
        var readings: [ManagedService: ServiceTelemetry] = [:]
        var adopted: Set<ManagedService> = []
        for service in managed {
            snapshot[service] = await supervisor.state(of: service)
            readings[service] = await supervisor.telemetry(of: service)
            if await supervisor.isExternal(of: service) {
                adopted.insert(service)
            }
        }
        services = managed
        states = snapshot
        telemetry = readings
        external = adopted
        if let engine {
            await engine.refresh(
                isExternal: adopted.contains(.ollama),
                isUp: snapshot[.ollama] == .running
            )
            engineStatus = engine.status
        }
    }

    /// Starts every service, then refreshes the snapshot.
    func startAll() async {
        await supervisor.startAll()
        await refresh()
    }

    /// Stops every service, then refreshes the snapshot.
    func stopAll() async {
        await supervisor.stopAll()
        await refresh()
    }

    /// Begins the periodic monitor loop if it is not already running.
    ///
    /// Each tick re-checks health (restarting crashed or unhealthy services within
    /// their budget) and refreshes the rendered snapshot.
    func startMonitoring() {
        guard monitor == nil else {
            return
        }
        monitor = Task { [weak self] in
            while !Task.isCancelled {
                guard let self else {
                    return
                }
                await supervisor.checkHealth()
                await refresh()
                try? await Task.sleep(for: monitorInterval)
            }
        }
    }

    /// Cancels the monitor loop.
    func stopMonitoring() {
        monitor?.cancel()
        monitor = nil
    }
}
