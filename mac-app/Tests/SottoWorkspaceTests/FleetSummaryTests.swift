// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import SottoDesign
@testable import SottoWorkspace
import Supervisor
import Testing

/// Tests for the one-line fleet summary at the top of the health dashboard.
///
/// It is a pure value so the wording is asserted here rather than inside a view: the
/// dashboard's whole job is to say, in one line, whether this Mac is well.
@Suite("Fleet summary line")
struct FleetSummaryTests {
    private func service(
        _ id: String,
        _ state: ServiceState,
        cpu: Double? = nil,
        memory: UInt64? = nil,
        restarts: Int = 0
    ) -> PanelService {
        PanelService(
            id: id,
            name: id,
            state: state,
            telemetry: ServiceTelemetry(
                cpuPercent: cpu, residentBytes: memory, uptime: nil, restarts: restarts
            )
        )
    }

    @Test("the headline is the fleet health, spelled the way the panel spells it")
    func headline() {
        let summary = FleetSummary(health: .healthy, services: [service("a", .running)])
        #expect(summary.title == HealthPresentation(for: .healthy).title)
        #expect(summary.accent == HealthPresentation(for: .healthy).accent)
    }

    @Test("the detail counts what is actually up")
    func runningCount() {
        let summary = FleetSummary(
            health: .degraded,
            services: [service("a", .running), service("b", .stopped), service("c", .starting)]
        )
        #expect(summary.detail.hasPrefix("1 of 3 running"))
    }

    @Test("measured totals join the detail line")
    func totals() {
        let summary = FleetSummary(
            health: .healthy,
            services: [
                service("a", .running, cpu: 12, memory: 1_000_000_000),
                service("b", .running, cpu: 6, memory: 2_000_000_000),
            ]
        )
        #expect(summary.detail == "2 of 2 running · 18% CPU · 3.0 GB")
    }

    @Test("nothing measured yet says only what is known")
    func noTotals() {
        let summary = FleetSummary(health: .idle, services: [service("a", .stopped)])
        #expect(summary.detail == "0 of 1 running")
    }

    @Test("restarts are called out, and only when there are any")
    func restarts() {
        let quiet = FleetSummary(health: .healthy, services: [service("a", .running)])
        #expect(!quiet.detail.contains("restart"))

        let once = FleetSummary(health: .healthy, services: [service("a", .running, restarts: 1)])
        #expect(once.detail.hasSuffix("1 restart"))

        let flapping = FleetSummary(
            health: .degraded,
            services: [service("a", .running, restarts: 2), service("b", .running, restarts: 3)]
        )
        #expect(flapping.detail.hasSuffix("5 restarts"))
    }

    @Test("an empty fleet still reads as a sentence")
    func emptyFleet() {
        let summary = FleetSummary(health: .idle, services: [])
        #expect(summary.detail == "0 of 0 running")
    }
}
