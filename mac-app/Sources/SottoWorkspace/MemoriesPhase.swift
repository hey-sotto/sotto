// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

/// What the Memory surface is doing right now.
///
/// `saving` is distinct from `loading` on the same terms as `ProjectsPhase`: a load may
/// blank the list, while a write must leave the text the human is looking at exactly
/// where it is and only disable the write controls.
public enum MemoriesPhase: Sendable, Equatable {
    /// Nothing in flight.
    case idle
    /// Reading the memory listing or the project names.
    case loading
    /// A create, edit, or forget is in flight.
    case saving
}
