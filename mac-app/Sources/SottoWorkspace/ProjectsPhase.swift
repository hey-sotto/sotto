// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

/// What the Projects surface is doing right now.
///
/// `saving` is distinct from `loading` because the pane treats them differently: a load
/// is allowed to blank the detail area, while a save must leave the fields the human is
/// looking at exactly where they are and only disable the write buttons.
public enum ProjectsPhase: Sendable, Equatable {
    /// Nothing in flight.
    case idle
    /// Reading the project list, a project's chats, or the tool catalog.
    case loading
    /// A create, update, or delete is in flight.
    case saving
}
