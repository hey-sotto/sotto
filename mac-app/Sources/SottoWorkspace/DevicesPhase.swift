// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

/// What the Devices surface is doing right now.
///
/// Renaming and revoking are separate cases rather than one `writing`: revoking cuts
/// a phone off mid-turn, and a pane that says which one is in flight is the difference
/// between a spinner and an explanation.
public enum DevicesPhase: Sendable, Equatable {
    /// Nothing in flight.
    case idle
    /// Reading the trust store.
    case loading
    /// A relabel is in flight.
    case renaming
    /// A revocation is in flight.
    case revoking
}
