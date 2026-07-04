// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import Foundation

/// The supervisor for the Mac's native services.
///
/// It starts, stops, and health-checks each service and tracks its `ServiceState` so
/// the menu bar can render it. A service is `running` once its process is alive and,
/// if it has a health probe, that probe passes. `checkHealth()` is the monitor tick:
/// it re-probes running services and restarts any that died or went unhealthy, up to a
/// per-service restart budget, after which the service is left `failed`.
///
/// Process launching and health probing are injected (`ServiceRunner`, `HealthProbe`)
/// so the supervision logic is exercised without spawning real processes or making
/// real network calls.
public actor Supervisor {
    /// The services this supervisor manages, in menu order.
    public let services: [ManagedService]

    private let specs: [ManagedService: ServiceSpec]
    private let runner: ServiceRunner
    private let probe: HealthProbe
    private let maxRestarts: Int
    private let readinessAttempts: Int
    private let readinessDelayNanoseconds: UInt64

    private var states: [ManagedService: ServiceState] = [:]
    private var processes: [ManagedService: RunningService] = [:]
    private var restartCounts: [ManagedService: Int] = [:]

    /// Creates a supervisor.
    ///
    /// - Parameters:
    ///   - specs: The services to manage, in menu order. Defaults to the native specs
    ///     for every `ManagedService`.
    ///   - runner: Launches service processes. Defaults to a real process runner.
    ///   - probe: Checks HTTP readiness endpoints. Defaults to a real HTTP probe.
    ///   - maxRestarts: Consecutive automatic restarts allowed per service before it
    ///     is left `failed`. A healthy monitor tick resets the count. Defaults to 3.
    ///   - readinessAttempts: Readiness polls after launch before giving up. Defaults
    ///     to 20.
    ///   - readinessDelayNanoseconds: Delay between readiness polls. Defaults to
    ///     250 ms.
    public init(
        specs: [ServiceSpec] = ServiceSpec.defaults,
        runner: ServiceRunner = ProcessServiceRunner(),
        probe: HealthProbe = HTTPHealthProbe(),
        maxRestarts: Int = 3,
        readinessAttempts: Int = 20,
        readinessDelayNanoseconds: UInt64 = 250_000_000
    ) {
        services = specs.map(\.service)
        self.specs = Dictionary(specs.map { ($0.service, $0) }) { first, _ in first }
        self.runner = runner
        self.probe = probe
        self.maxRestarts = maxRestarts
        self.readinessAttempts = readinessAttempts
        self.readinessDelayNanoseconds = readinessDelayNanoseconds
    }

    /// The current lifecycle state of a service (`.stopped` if unmanaged).
    ///
    /// - Parameter service: The service to query.
    public func state(of service: ManagedService) -> ServiceState {
        states[service] ?? .stopped
    }

    /// The number of automatic restarts spent on a service.
    ///
    /// - Parameter service: The service to query.
    public func restartCount(of service: ManagedService) -> Int {
        restartCounts[service] ?? 0
    }

    /// Starts a service and waits for it to become ready.
    ///
    /// This is operator-initiated, so it resets the service's restart budget.
    ///
    /// - Parameter service: The service to start.
    public func start(_ service: ManagedService) async {
        await start(service, resetBudget: true)
    }

    /// Stops a service and tears down its process.
    ///
    /// - Parameter service: The service to stop.
    public func stop(_ service: ManagedService) {
        processes[service]?.terminate()
        processes[service] = nil
        states[service] = .stopped
    }

    /// Restarts a service: tears down any running process and starts it fresh.
    ///
    /// This is the operator's restart control, distinct from the automatic restart a
    /// monitor tick performs on a crashed service. Being operator-initiated, it resets
    /// the restart budget (via `start`), so a service the supervisor had given up on
    /// gets a clean slate. Restarting a stopped service simply starts it.
    ///
    /// - Parameter service: The service to restart.
    public func restart(_ service: ManagedService) async {
        stop(service)
        await start(service)
    }

    /// Starts every managed service.
    public func startAll() async {
        for service in services {
            await start(service)
        }
    }

    /// Stops every managed service.
    public func stopAll() {
        for service in services {
            stop(service)
        }
    }

    /// Re-checks every running service and restarts any that died or went unhealthy.
    ///
    /// A service that exhausts its restart budget is left `failed` and no longer
    /// retried by this tick.
    public func checkHealth() async {
        for service in services where states[service] == .running {
            guard let probed = processes[service] else {
                continue
            }
            let healthy = await isHealthy(service)
            // Actor reentrancy: an operator stop()/restart() can run during the probe
            // await above. Re-confirm the service is still running the very process we
            // probed before acting, mirroring the process-identity guard in start().
            // Otherwise a tick could resurrect a service the operator just stopped, or
            // restart against a process a concurrent restart already replaced.
            guard states[service] == .running, processes[service] === probed else {
                continue
            }
            if healthy {
                // A healthy tick means the service is stable, so the budget counts
                // consecutive failures rather than lifetime restarts: reset it.
                restartCounts[service] = 0
                continue
            }
            await handleUnhealthy(service)
        }
    }

    // MARK: - Internals

    private func start(_ service: ManagedService, resetBudget: Bool) async {
        guard let spec = specs[service] else {
            return
        }
        if resetBudget {
            restartCounts[service] = 0
        }
        if states[service] == .running || states[service] == .starting {
            return
        }

        states[service] = .starting
        let process: RunningService
        do {
            process = try runner.launch(spec)
        } catch {
            states[service] = .failed
            return
        }
        processes[service] = process

        let ready = await waitUntilReady(service, spec: spec)
        // A concurrent stop() or a newer start()/restart() during the readiness await
        // wins: only the launch that still owns the service's process slot may finalize
        // its state. Otherwise a stale in-flight start could clobber the state or orphan
        // the process a restart just launched.
        guard states[service] == .starting, processes[service] === process else {
            return
        }
        if ready {
            states[service] = .running
        } else {
            process.terminate()
            processes[service] = nil
            states[service] = .failed
        }
    }

    private func waitUntilReady(_ service: ManagedService, spec: ServiceSpec) async -> Bool {
        for attempt in 0 ..< readinessAttempts {
            guard let process = processes[service], process.isRunning else {
                return false
            }
            if let url = spec.healthURL {
                if await probe.isHealthy(url) {
                    return true
                }
            } else {
                // Liveness-only: an alive process is ready.
                return true
            }
            if attempt < readinessAttempts - 1 {
                try? await Task.sleep(nanoseconds: readinessDelayNanoseconds)
            }
        }
        return false
    }

    private func isHealthy(_ service: ManagedService) async -> Bool {
        guard let process = processes[service], process.isRunning else {
            return false
        }
        guard let url = specs[service]?.healthURL else {
            return true
        }
        return await probe.isHealthy(url)
    }

    private func handleUnhealthy(_ service: ManagedService) async {
        let spent = restartCounts[service] ?? 0
        guard spent < maxRestarts else {
            processes[service]?.terminate()
            processes[service] = nil
            states[service] = .failed
            return
        }
        restartCounts[service] = spent + 1
        processes[service]?.terminate()
        processes[service] = nil
        states[service] = .stopped
        await start(service, resetBudget: false)
    }
}
