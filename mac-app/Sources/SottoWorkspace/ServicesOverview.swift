// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import SottoDesign
import Supervisor
import SwiftUI

/// The Services detail shown when no service is selected: the fleet health and telemetry
/// dashboard, followed by a plain-language guide to what actually needs to run.
///
/// The dashboard is the answer to "is this Mac well, and what is it costing me"; the
/// guide below is the answer to "what do I even need on", which a first-run user asks
/// and an experienced one scrolls past. Presentation only: the values arrive from the
/// supervisor and nothing here reaches for them.
public struct ServicesOverview: View {
    private let health: SupervisorHealth
    private let services: [PanelService]

    /// Creates the overview.
    ///
    /// - Parameters:
    ///   - health: The aggregate fleet health. Defaults to idle, for previews.
    ///   - services: Every managed service with its state and telemetry. Defaults to
    ///     none, which renders the guide alone.
    public init(health: SupervisorHealth = .idle, services: [PanelService] = []) {
        self.health = health
        self.services = services
    }

    public var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 22) {
                if !services.isEmpty {
                    dashboard
                    Divider().overlay(SottoColor.slateDim.opacity(0.4))
                }
                guide
            }
            .padding(28)
            .frame(maxWidth: .infinity, alignment: .topLeading)
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
        .background(SottoColor.surface0)
    }

    // MARK: - Dashboard

    private var dashboard: some View {
        let summary = FleetSummary(health: health, services: services)
        return VStack(alignment: .leading, spacing: 14) {
            VStack(alignment: .leading, spacing: 4) {
                Text(summary.title)
                    .font(SottoFont.heading(size: 22))
                    .foregroundStyle(summary.accent)
                Text(summary.detail)
                    .font(SottoFont.body(size: 13))
                    .monospacedDigit()
                    .foregroundStyle(SottoColor.slate)
            }
            // The trait goes on the combined element, not on the title inside it: combining
            // replaces the children's semantics, so a header trait on the child is dropped.
            .accessibilityElement(children: .combine)
            .accessibilityLabel("\(summary.title). \(summary.detail)")
            .sottoHeading()
            VStack(spacing: 0) {
                columnHeadings
                ForEach(services) { service in
                    dashboardRow(service)
                }
            }
        }
    }

    private var columnHeadings: some View {
        HStack(spacing: 12) {
            Text("SERVICE")
                .frame(maxWidth: .infinity, alignment: .leading)
            ForEach(["CPU", "MEMORY", "UPTIME", "RESTARTS"], id: \.self) { heading in
                Text(heading)
                    .frame(width: 76, alignment: .trailing)
            }
        }
        .font(SottoFont.body(size: 10, weight: .semibold))
        .tracking(0.8)
        .foregroundStyle(SottoColor.slate)
        .padding(.vertical, 6)
        .accessibilityHidden(true)
    }

    private func dashboardRow(_ service: PanelService) -> some View {
        let telemetry = service.telemetry
        return HStack(spacing: 12) {
            HStack(spacing: 10) {
                LevelMeter(state: service.state, cpuPercent: telemetry?.cpuPercent)
                Text(service.name)
                    .font(SottoFont.body(size: 13))
                    .foregroundStyle(SottoColor.mint)
                Text(service.state.label)
                    .font(SottoFont.body(size: 11, weight: .medium))
                    .foregroundStyle(MeterAppearance(for: service.state).color)
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            value(TelemetryFormat.cpu(telemetry?.cpuPercent))
            value(TelemetryFormat.memory(telemetry?.residentBytes))
            value(TelemetryFormat.uptime(telemetry?.uptime))
            value(
                TelemetryFormat.restarts(telemetry?.restarts ?? 0),
                isNotable: (telemetry?.restarts ?? 0) > 0
            )
        }
        .padding(.vertical, 5)
        .accessibilityElement(children: .combine)
        .accessibilityLabel(accessibilityLabel(for: service))
    }

    private func value(_ text: String, isNotable: Bool = false) -> some View {
        Text(text)
            .font(SottoFont.body(size: 12))
            .monospacedDigit()
            .foregroundStyle(isNotable ? SottoColor.peach : SottoColor.mint)
            .frame(width: 76, alignment: .trailing)
    }

    /// The whole row as one spoken sentence, so VoiceOver reads a service's numbers
    /// together rather than as four orphaned values in a table.
    private func accessibilityLabel(for service: PanelService) -> String {
        let telemetry = service.telemetry
        return """
        \(service.name), \(service.state.label), \
        CPU \(TelemetryFormat.cpu(telemetry?.cpuPercent)), \
        memory \(TelemetryFormat.memory(telemetry?.residentBytes)), \
        uptime \(TelemetryFormat.uptime(telemetry?.uptime)), \
        restarts \(TelemetryFormat.restarts(telemetry?.restarts ?? 0))
        """
    }

    // MARK: - Guide

    private var guide: some View {
        VStack(alignment: .leading, spacing: 18) {
            VStack(alignment: .leading, spacing: 6) {
                Text("What needs to run?")
                    .font(SottoFont.heading(size: 22))
                    .foregroundStyle(SottoColor.mint)
                    .sottoHeading()
                Text("You do not need everything on at once. Turn on only what you plan to use.")
                    .font(SottoFont.body(size: 13))
                    .foregroundStyle(SottoColor.slate)
            }
            VStack(alignment: .leading, spacing: 12) {
                row(symbol: "keyboard", title: "Type to Sotto", need: "Orchestrator and Model engine.")
                row(symbol: "waveform", title: "Talk to Sotto", need: "Also Speech to text and Text to speech.")
                row(symbol: "iphone", title: "Use your phone", need: "Also Transport.")
            }
            Text("Select a service on the left to start it or see what it does.")
                .font(SottoFont.body(size: 12))
                .foregroundStyle(SottoColor.slate)
        }
    }

    private func row(symbol: String, title: String, need: String) -> some View {
        HStack(alignment: .firstTextBaseline, spacing: 10) {
            Image(systemName: symbol)
                .font(.system(size: 14))
                .foregroundStyle(SottoColor.amber)
                .frame(width: 20)
            VStack(alignment: .leading, spacing: 1) {
                Text(title)
                    .font(SottoFont.body(size: 13, weight: .semibold))
                    .foregroundStyle(SottoColor.mint)
                Text(need)
                    .font(SottoFont.body(size: 12))
                    .foregroundStyle(SottoColor.slate)
            }
        }
    }
}

#Preview {
    ServicesOverview(
        health: .degraded,
        services: [
            PanelService(
                id: "ollama", name: "Model engine (Ollama)", state: .running,
                telemetry: ServiceTelemetry(
                    cpuPercent: 187.4, residentBytes: 18_300_000_000, uptime: 9000, restarts: 0
                )
            ),
            PanelService(
                id: "orchestrator", name: "Orchestrator", state: .running,
                telemetry: ServiceTelemetry(
                    cpuPercent: 2.1, residentBytes: 148_000_000, uptime: 9000, restarts: 2
                )
            ),
            PanelService(id: "sidecar", name: "Transport (sidecar)", state: .stopped),
        ]
    )
    .frame(width: 660, height: 560)
}
