// SPDX-License-Identifier: AGPL-3.0-only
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
/// Process launching, health probing, process sampling, and the clock are injected
/// (`ServiceRunner`, `HealthProbe`, `ProcessSampler`, `now`) so the supervision logic is
/// exercised without spawning real processes, making real network calls, or waiting for
/// real time to pass.
public actor Supervisor {
    /// The services this supervisor manages, in menu order.
    public private(set) var services: [ManagedService]

    private var specs: [ManagedService: ServiceSpec]
    private let runner: ServiceRunner
    private let probe: HealthProbe
    private let sampler: ProcessSampler
    private let maxRestarts: Int
    private let readinessAttempts: Int
    private let readinessDelayNanoseconds: UInt64
    private let now: @Sendable () -> Date
    private let autobumpLock: AutobumpLock?

    private var states: [ManagedService: ServiceState] = [:]
    private var processes: [ManagedService: RunningService] = [:]
    private var restartCounts: [ManagedService: Int] = [:]
    /// Names the newest launch of each service, so a launch that a stop or a newer start overtook
    /// while it was awaiting the runner can tell and leave the service alone.
    private var launchTokens: [ManagedService: Int] = [:]
    private var surfacedRestarts: [ManagedService: Int] = [:]
    private var records: [ManagedService: TelemetryRecord] = [:]
    /// Services adopted as already-running rather than launched here: an externally
    /// managed instance (its own launchd agent, Homebrew, an observability-proxy
    /// stack) was already serving the readiness endpoint, so the supervisor tracks
    /// it as running without owning a process (issue #380). It samples no telemetry
    /// for these (not our pid) and re-probes the endpoint rather than a process on
    /// each monitor tick.
    private var external: Set<ManagedService> = []
    /// Services the operator stopped. The monitor tick never adopts these back; only an explicit
    /// start clears the mark. A crash or an unhealthy restart does not set it.
    private var userStopped: Set<ManagedService> = []

    /// What the supervisor remembers about one running process between samples.
    ///
    /// CPU time is cumulative, so a percentage needs the previous reading and the
    /// instant it was taken; uptime needs the launch instant, which is the supervisor's
    /// own bookkeeping rather than anything read from the process.
    private struct TelemetryRecord {
        var startedAt: Date
        var lastSample: ProcessSample?
        var lastSampledAt: Date?
        var cpuPercent: Double?
        var residentBytes: UInt64?
    }

    /// Creates a supervisor.
    ///
    /// - Parameters:
    ///   - specs: The services to manage, in menu order. Defaults to the native specs
    ///     for every `ManagedService`.
    ///   - runner: Launches service processes. Defaults to a real process runner.
    ///   - probe: Runs each service's readiness check. Defaults to a real probe.
    ///   - sampler: Reads a running process's CPU and memory. Defaults to the real
    ///     `proc_pid_rusage` sampler.
    ///   - maxRestarts: Consecutive automatic restarts allowed per service before it
    ///     is left `failed`. A healthy monitor tick resets the count. Defaults to 3.
    ///   - readinessAttempts: Readiness polls after launch before giving up, used only
    ///     when `readinessDelayNanoseconds` is zero (a test driving the loop with no
    ///     delay, where a wall-clock window means nothing). With a real poll delay the
    ///     window comes from each spec's `readinessTimeout`. Defaults to 20.
    ///   - readinessDelayNanoseconds: Delay between readiness polls. Defaults to
    ///     250 ms.
    ///   - now: The clock, injectable so uptime and CPU rates are assertable.
    ///   - autobumpLock: When set, Ollama is left alone (never restarted, booted out or
    ///     relaunched, so its plist is never rewritten) while an autobump lock is live. The
    ///     app passes the real one; nil (the default) never stands back.
    public init(
        specs: [ServiceSpec] = ServiceSpec.defaults,
        runner: ServiceRunner = ProcessServiceRunner(),
        probe: HealthProbe = ServiceHealthProbe(),
        sampler: ProcessSampler = LibprocSampler(),
        maxRestarts: Int = 3,
        readinessAttempts: Int = 20,
        readinessDelayNanoseconds: UInt64 = 250_000_000,
        now: @escaping @Sendable () -> Date = { Date() },
        autobumpLock: AutobumpLock? = nil
    ) {
        services = specs.map(\.service)
        self.specs = Dictionary(specs.map { ($0.service, $0) }) { first, _ in first }
        self.runner = runner
        self.probe = probe
        self.sampler = sampler
        self.maxRestarts = maxRestarts
        self.readinessAttempts = readinessAttempts
        self.readinessDelayNanoseconds = readinessDelayNanoseconds
        self.now = now
        self.autobumpLock = autobumpLock
    }

    /// The current lifecycle state of a service (`.stopped` if unmanaged).
    ///
    /// - Parameter service: The service to query.
    public func state(of service: ManagedService) -> ServiceState {
        states[service] ?? .stopped
    }

    /// Whether `service` is running as an adopted external instance rather than one
    /// this supervisor launched: it reports no telemetry (not our process) and the
    /// UI can label it as managed elsewhere (issue #380).
    public func isExternal(of service: ManagedService) -> Bool {
        external.contains(service)
    }

    /// The restart budget spent on a service: CONSECUTIVE automatic restarts.
    ///
    /// A healthy monitor tick resets this, because it decides when to give up on a
    /// service that will not stay up. It is not the number to show a human; that one is
    /// `ServiceTelemetry.restarts`, which survives a recovery.
    ///
    /// - Parameter service: The service to query.
    public func restartCount(of service: ManagedService) -> Int {
        restartCounts[service] ?? 0
    }

    /// What a service is currently costing, plus how often it has been restarted.
    ///
    /// A service that is not running reports no live readings at all (nil, not zero).
    /// The restart count survives a recovery (unlike the budget above), because a service
    /// that crashes and comes back every ten minutes is precisely the one an operator
    /// needs to see; it resets only on an operator action.
    ///
    /// - Parameter service: The service to query.
    public func telemetry(of service: ManagedService) -> ServiceTelemetry {
        guard let record = records[service] else {
            return ServiceTelemetry(restarts: surfacedRestarts[service] ?? 0)
        }
        return ServiceTelemetry(
            cpuPercent: record.cpuPercent,
            residentBytes: record.residentBytes,
            uptime: now().timeIntervalSince(record.startedAt),
            restarts: surfacedRestarts[service] ?? 0
        )
    }

    /// Replaces the launch specs, leaving running processes alone.
    ///
    /// Settings are edited while the fleet is up, so a changed port or relay has to
    /// reach the next launch of that service rather than waiting for the next app
    /// launch. Nothing is restarted from here: killing a healthy service the moment an
    /// unrelated field changed would be a surprising thing for a settings form to do.
    ///
    /// A service whose *readiness address* moved is a different story. It keeps running
    /// on its old port, fails its next monitor probe (which now checks the new one), and
    /// is restarted by `checkHealth` within its restart budget, coming back on the new
    /// port. That is the intended way a port change lands; a service whose spec changed
    /// in some way readiness cannot see (the relay) simply picks it up at its next
    /// start.
    ///
    /// - Parameter specs: The new specs, in menu order.
    public func reconfigure(specs: [ServiceSpec]) {
        services = specs.map(\.service)
        self.specs = Dictionary(specs.map { ($0.service, $0) }) { first, _ in first }
    }

    /// Starts a service and waits for it to become ready.
    ///
    /// This is operator-initiated, so it resets the service's restart budget.
    ///
    /// - Parameter service: The service to start.
    /// - Returns: The state the start left the service in, read with no suspension after the start.
    @discardableResult
    public func start(_ service: ManagedService) async -> ServiceState {
        await start(service, resetBudget: true)
        return states[service] ?? .stopped
    }

    /// Stops a service and tears down its process.
    ///
    /// - Parameter service: The service to stop.
    public func stop(_ service: ManagedService) {
        // A held service is autobump's: no terminate, no bootout. The state says why.
        if isHeldByAutobump(service) {
            states[service] = .heldByAutobump
            return
        }
        userStopped.insert(service)
        processes[service]?.terminate()
        processes[service] = nil
        // An adopted external service has no process here to terminate; dropping the
        // marker means a later start() re-evaluates it (adopt again if still serving,
        // or launch if the external instance is gone).
        external.remove(service)
        states[service] = .stopped
        surfacedRestarts[service] = 0
        // The readings belonged to a process that no longer exists. Keeping them would
        // leave a stopped service showing the CPU and memory it had a moment ago.
        records[service] = nil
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
        // Held: stop() would boot the agent out and start() would not bring it back.
        if isHeldByAutobump(service) {
            states[service] = .heldByAutobump
            return
        }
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
        // Services settled by the passes below were just probed and sampled: this tick leaves them be,
        // so the adopting tick neither re-probes (a flaky second answer could boot out a service just
        // confirmed healthy) nor takes a second, near-zero-interval CPU reading.
        let settled = await adoptRunningAgents().union(recoverRetainedAgents())
        for service in services
            where !settled.contains(service) && (states[service] == .running || states[service] == .heldByAutobump)
        {
            if await standBackForAutobump(service) {
                continue
            }
            // An adopted external service owns no process: re-probe its endpoint
            // instead of a process, and flip it to stopped if the external instance
            // went away (its own supervisor will bring it back; this one does not own
            // it, so it never restarts it). This keeps the status honest both ways.
            if external.contains(service) {
                guard let check = specs[service]?.readiness else {
                    continue
                }
                let stillServing = await probe.isHealthy(check)
                guard states[service] == .running, external.contains(service) else {
                    continue
                }
                if !stillServing {
                    external.remove(service)
                    states[service] = .stopped
                    records[service] = nil
                }
                continue
            }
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
                sampleTelemetry(service)
                continue
            }
            await handleUnhealthy(service)
        }
    }

    // MARK: - Internals

    private func nextLaunchToken(_ service: ManagedService) -> Int {
        let token = (launchTokens[service] ?? 0) + 1
        launchTokens[service] = token
        return token
    }

    private func start(_ service: ManagedService, resetBudget: Bool) async {
        guard let spec = specs[service] else {
            return
        }
        userStopped.remove(service)
        if resetBudget {
            // An operator action is a new baseline for both counters: the consecutive
            // failure budget, and the count the dashboard shows.
            restartCounts[service] = 0
            surfacedRestarts[service] = 0
        }
        if states[service] == .running || states[service] == .starting {
            return
        }
        if isHeldByAutobump(service) {
            states[service] = .heldByAutobump
            return
        }

        states[service] = .starting

        // Adopt an already-healthy service instead of spawning a duplicate. When
        // something the supervisor did not launch is already serving the readiness
        // endpoint (ollama under its own launchd agent or an observability-proxy
        // stack, a durable orchestrator, etc.), launching our own would clash on the
        // port and flap as failed even though the service is healthy (issue #380).
        // Only endpoint checks can prove this, and only services flagged
        // `adoptExternal` (ollama) defer to an outside instance; the app owns the rest
        // and launches them. Re-confirm state after the probe await, since a concurrent
        // stop() could have run (the same reentrancy guard the launch path uses).
        if spec.adoptExternal, spec.readiness.isEndpointCheck, await probe.isHealthy(spec.readiness) {
            guard states[service] == .starting else {
                return
            }
            external.insert(service)
            processes[service] = nil
            records[service] = nil
            states[service] = .running
            return
        }
        external.remove(service)

        let launchedAt = now()
        guard let (process, adopted) = await launchOwned(service, spec: spec) else {
            return
        }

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
            // Uptime counts from the launch, not from the moment readiness passed: a
            // service that took 15 seconds to come up has been up for those 15 seconds.
            // The first sample lands here so the next monitor tick has a previous
            // reading to compute a rate against.
            // An adopted process has been up since the kernel says it started.
            let startedAt = adopted ? sampler.startDate(pid: process.processIdentifier) ?? launchedAt : launchedAt
            records[service] = TelemetryRecord(startedAt: startedAt)
            sampleTelemetry(service)
        } else if process.isDurable, process.isLoaded {
            // A launchd agent still loaded is slow, not dead: leave it, report failed, and let a
            // later healthy tick promote it. Booting it out would undo a start that was working.
            states[service] = .failed
            records[service] = nil
        } else {
            process.terminate()
            processes[service] = nil
            states[service] = .failed
            records[service] = nil
        }
    }

    /// Launches a service and returns the handle this launch now owns, or nil when it failed or was
    /// overtaken.
    ///
    /// The launch awaits the runner (a relaunch waits for the old agent to exit), so a stop() or a
    /// newer start() may run meanwhile. A newer start owns the label; after a plain stop nothing does,
    /// so the agent this launch just loaded is booted out rather than left running.
    private func launchOwned(
        _ service: ManagedService, spec: ServiceSpec
    ) async -> (process: RunningService, adopted: Bool)? {
        let token = nextLaunchToken(service)
        let process: RunningService
        var adopted = false
        if let existing = await runner.adopt(spec) {
            // An agent already running with the plist a launch would write: keep it, no reload.
            process = existing
            adopted = true
        } else {
            do {
                process = try await runner.launch(spec)
            } catch {
                if launchTokens[service] == token, states[service] == .starting {
                    states[service] = .failed
                }
                return nil
            }
        }
        // Not terminated: this relies on the overtaking launch replacing the same underlying resource
        // (the launchd label, whose next bootout tears this agent down). A runner that hands out a
        // distinct process per launch and truly suspends here would strand it, so it must clean up itself.
        guard launchTokens[service] == token else {
            return nil
        }
        guard states[service] == .starting else {
            process.terminate()
            return nil
        }
        processes[service] = process
        return (process, adopted)
    }

    /// Reads one service's process and folds the reading into its telemetry record.
    ///
    /// A sample the kernel will not answer (the process exited between the liveness
    /// check and here) leaves the previous readings alone rather than zeroing them.
    private func sampleTelemetry(_ service: ManagedService) {
        guard let process = processes[service],
              var record = records[service],
              let sample = sampler.sample(pid: process.processIdentifier)
        else {
            return
        }
        let sampledAt = now()
        if let previous = record.lastSample, let previousAt = record.lastSampledAt {
            let elapsed = sampledAt.timeIntervalSince(previousAt)
            if elapsed > 0 {
                // Percent of one core, so a service on three cores reads ~300%. Clamped
                // at zero only against a counter that went backwards (a pid reused by a
                // restart), never at the top: hiding a saturated model engine behind
                // "100%" would defeat the point of showing the number.
                record.cpuPercent = max(0, (sample.cpuSeconds - previous.cpuSeconds) / elapsed * 100)
            }
        }
        record.residentBytes = sample.residentBytes
        record.lastSample = sample
        record.lastSampledAt = sampledAt
        records[service] = record
    }

    private func waitUntilReady(_ service: ManagedService, spec: ServiceSpec) async -> Bool {
        let attempts = readinessPolls(for: spec)
        for attempt in 0 ..< attempts {
            // Gone means launchd no longer knows the agent. A loaded agent with no pid yet is still
            // starting (the login domain spawns on demand), so keep polling.
            guard let process = processes[service], process.isLoaded else {
                return false
            }
            if spec.readiness == .liveness {
                // No readiness surface: an alive process is ready, and the probe is not
                // consulted at all rather than asked a question with one legal answer.
                if process.isRunning {
                    return true
                }
            } else if await probe.isHealthy(spec.readiness) {
                return true
            }
            if attempt < attempts - 1 {
                try? await Task.sleep(nanoseconds: readinessDelayNanoseconds)
            }
        }
        return false
    }

    /// How many readiness polls a spec's window buys at the configured poll delay.
    ///
    /// The window belongs to the service (a model-loading orchestrator needs minutes of
    /// patience; Ollama binds in a second), so it lives on the spec rather than being one
    /// number for the whole fleet. With no delay between polls there is no wall clock to
    /// measure a window against, which is the case a test drives, so the injected attempt
    /// count is used directly there.
    private func readinessPolls(for spec: ServiceSpec) -> Int {
        let pollSeconds = Double(readinessDelayNanoseconds) / 1_000_000_000
        guard pollSeconds > 0 else {
            return readinessAttempts
        }
        return max(1, Int((spec.readinessTimeout / pollSeconds).rounded(.up)))
    }

    /// Autobump owns Ollama while its lock is live: it stops the agent for a measurement window
    /// and kickstarts it to switch versions. Restarting here would bootout and rewrite the plist
    /// under it, so the tick stands back without spending restart budget. Returns true when the
    /// tick should skip this service.
    private func standBackForAutobump(_ service: ManagedService) async -> Bool {
        if isHeldByAutobump(service) {
            states[service] = .heldByAutobump
            return true
        }
        guard states[service] == .heldByAutobump else {
            return false
        }
        // The lock is gone or stale: the normal path resumes with a fresh budget.
        restartCounts[service] = 0
        if processes[service] == nil, !external.contains(service) {
            // Held before it ever launched (an operator start during the hold): honor that
            // start now, which adopts an Ollama autobump left running or launches one.
            states[service] = .stopped
            await start(service, resetBudget: false)
            return true
        }
        states[service] = .running
        return false
    }

    private func isHeldByAutobump(_ service: ManagedService) -> Bool {
        service == .ollama && autobumpLock?.isHeld() == true
    }

    private func isHealthy(_ service: ManagedService) async -> Bool {
        guard let process = processes[service], process.isRunning else {
            return false
        }
        guard let check = specs[service]?.readiness, check != .liveness else {
            return true
        }
        return await probe.isHealthy(check)
    }

    private func handleUnhealthy(_ service: ManagedService) async {
        let spent = restartCounts[service] ?? 0
        guard spent < maxRestarts else {
            processes[service]?.terminate()
            processes[service] = nil
            states[service] = .failed
            records[service] = nil
            return
        }
        restartCounts[service] = spent + 1
        surfacedRestarts[service] = (surfacedRestarts[service] ?? 0) + 1
        processes[service]?.terminate()
        processes[service] = nil
        states[service] = .stopped
        // The replacement process is a new one: its uptime starts over, and its CPU rate
        // must not be computed against the dead process's counter.
        records[service] = nil
        await start(service, resetBudget: false)
    }
}

// MARK: - Adoption and recovery (monitor tick)

extension Supervisor {
    /// Takes over agents that are already running under a sotto label (a service that outlived the
    /// app, or one launchd started at login) so the status is honest and "Start all" does not reboot
    /// a healthy agent. Touches only stopped services the operator did not stop, never boots
    /// anything out, and leaves the service stopped until the agent is ready. Returns the services it
    /// took over.
    private func adoptRunningAgents() async -> Set<ManagedService> {
        var adopted: Set<ManagedService> = []
        for service in services {
            guard (states[service] ?? .stopped) == .stopped,
                  !userStopped.contains(service),
                  let spec = specs[service],
                  !isHeldByAutobump(service)
            else {
                continue
            }
            let token = nextLaunchToken(service)
            guard let handle = await runner.adopt(spec), canFinishAdoption(service, token: token) else {
                continue
            }
            let healthy = spec.readiness == .liveness ? handle.isRunning : await probe.isHealthy(spec.readiness)
            guard healthy, canFinishAdoption(service, token: token) else {
                continue
            }
            processes[service] = handle
            external.remove(service)
            states[service] = .running
            records[service] = TelemetryRecord(startedAt: sampler.startDate(pid: handle.processIdentifier) ?? now())
            sampleTelemetry(service)
            adopted.insert(service)
        }
        return adopted
    }

    private func canFinishAdoption(_ service: ManagedService, token: Int) -> Bool {
        launchTokens[service] == token
            && (states[service] ?? .stopped) == .stopped
            && !userStopped.contains(service)
            && !isHeldByAutobump(service)
    }

    /// A durable agent whose readiness window ran out is kept loaded (`.failed`). Once it answers
    /// its probe, the next tick promotes it to running. Returns the services it promoted.
    private func recoverRetainedAgents() async -> Set<ManagedService> {
        var recovered: Set<ManagedService> = []
        for service in services where states[service] == .failed {
            guard let process = processes[service], !isHeldByAutobump(service) else {
                continue
            }
            guard process.isLoaded else {
                processes[service] = nil
                continue
            }
            let healthy: Bool = if let check = specs[service]?.readiness, check != .liveness {
                await probe.isHealthy(check)
            } else {
                process.isRunning
            }
            guard healthy, states[service] == .failed, processes[service] === process else {
                continue
            }
            restartCounts[service] = 0
            states[service] = .running
            records[service] = TelemetryRecord(startedAt: sampler.startDate(pid: process.processIdentifier) ?? now())
            sampleTelemetry(service)
            recovered.insert(service)
        }
        return recovered
    }
}
