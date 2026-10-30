// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import Foundation
import OrchestratorClient
import Supervisor

/// What a save does outside the settings file: the fleet's launch configuration and the
/// login item.
///
/// Both are effects on live system state, so they are a seam: the unit gate proves a
/// save reconfigures the supervisor and registers the login item without launching a
/// process or touching the user's login items.
public protocol SettingsApplier: Sendable {
    /// Hands the supervisor the launch configuration the new settings describe.
    ///
    /// - Parameter configuration: The ports and relay to launch with.
    func apply(_ configuration: ServiceConfiguration) async

    /// Registers or unregisters Sotto as a login item.
    ///
    /// - Parameter enabled: Whether Sotto should launch at login.
    /// - Throws: When the registration is refused (an unsigned or misplaced bundle,
    ///   which is the normal case during local development).
    func setLoginItem(enabled: Bool) async throws
}

/// Everything the Tools group of Settings needs from the orchestrator.
///
/// The catalog (`GET /v1/tools`) says what a tool is, the policy read
/// (`GET /v1/tools/policy`) says whether it is on at the global scope, and the
/// write-through (`PUT /v1/tools/policy`) changes that
/// (`docs/specs/tools.md` sections 4.1, 4.4, 4.5). Nothing is remembered locally: the
/// surface shows what the canonical store says, including a toggle the phone flipped.
public protocol ToolPolicyService: Sendable {
    /// The whole tool registry, in declaration order (tools.md section 4.5).
    func catalog() async throws -> [ToolCatalogEntry]

    /// Every tool's stored row and effective enablement at the global scope
    /// (tools.md section 4.4).
    func policy() async throws -> [ToolPolicyEntry]

    /// Writes one tool's global enablement through to the canonical store.
    ///
    /// - Parameters:
    ///   - enabled: Whether the global scope enables the tool.
    ///   - tool: The tool's registry name.
    func setEnabled(_ enabled: Bool, tool: String) async throws
}

/// `ToolPolicyService` over the live data-plane client.
public struct OrchestratorToolPolicyService: ToolPolicyService {
    private let client: OrchestratorClient

    /// Creates the adapter over a data-plane client.
    public init(client: OrchestratorClient) {
        self.client = client
    }

    public func catalog() async throws -> [ToolCatalogEntry] {
        try await client.listTools()
    }

    public func policy() async throws -> [ToolPolicyEntry] {
        try await client.toolPolicy(scope: .global)
    }

    public func setEnabled(_ enabled: Bool, tool: String) async throws {
        _ = try await client.setToolPolicy(tool: tool, enabled: enabled)
    }
}
