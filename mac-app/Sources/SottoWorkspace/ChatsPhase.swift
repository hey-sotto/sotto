// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

/// What the Chats surface is doing right now.
///
/// Three states rather than a pair of booleans, because the compose box gates on
/// exactly one of them: a turn may only start from `idle`. A load in flight is not
/// "idle enough", since its own assignment would land on top of the new turn.
public enum ChatsPhase: Sendable, Equatable {
    /// Nothing in flight.
    case idle
    /// Reading the chat list or a transcript.
    case loading
    /// A turn is streaming.
    case streaming
}
