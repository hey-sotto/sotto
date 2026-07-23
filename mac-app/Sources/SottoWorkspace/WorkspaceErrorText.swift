// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import OrchestratorClient
import TransportClient

/// Renders one data-plane or control-plane failure as a single line safe to show in
/// a pane.
///
/// The orchestrator's envelope already carries the message worth showing
/// (`docs/specs/api.md` section 9), and so does the sidecar's structured error
/// (`docs/specs/transport.md` section 2.4), so both are surfaced verbatim rather than
/// re-worded. Everything else falls back to the error's own description instead of
/// the surface inventing wording for a failure it does not understand.
///
/// Shared by every workspace surface so a transport failure reads identically whether
/// it happened in Chats or in Devices.
func describeWorkspaceError(_ error: Error) -> String {
    switch error {
    case let OrchestratorError.api(_, message, _, _, _):
        message
    case let OrchestratorError.transport(detail):
        "Could not reach the brain: \(detail)"
    case let OrchestratorError.malformedResponse(detail):
        "The brain answered in an unexpected shape: \(detail)"
    case OrchestratorError.truncatedStream:
        "The reply stopped before it finished."
    case let SidecarError.connectionFailed(reason):
        "Could not reach the transport: \(reason)"
    case let SidecarError.rpc(_, message):
        message
    case SidecarError.malformedMessage:
        "The transport answered in an unexpected shape."
    case SidecarError.closed:
        "The transport closed the connection."
    default:
        String(describing: error)
    }
}
