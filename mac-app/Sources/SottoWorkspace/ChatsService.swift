// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import Foundation
import OrchestratorClient

/// Everything the Chats surface needs from the orchestrator data plane.
///
/// A protocol rather than the client itself so `ChatsModel` is driven by an in-memory
/// double in the unit gate: the whole surface (open a chat, stream a turn, rename,
/// delete) is exercised with no orchestrator, no sidecar, and no network.
///
/// The listing calls answer whole collections, not pages: cursor following belongs to
/// the adapter (`docs/specs/data-and-rest.md` section 3.4), not to a view model.
public protocol ChatsService: Sendable {
    /// Every chat, hidden voice chats included, most recently active first
    /// (data-and-rest.md section 4.5, read with `hidden=any`). One read feeds Pinned,
    /// Recents, and the Voice commands section.
    func chats() async throws -> [Chat]

    /// Every project, the default one included, so the list can tell a chat that is in
    /// a project from one that is not, and a move can name its target
    /// (data-and-rest.md section 4.2).
    func projects() async throws -> [Project]

    /// One chat's messages in chronological order (data-and-rest.md section 4.7).
    func messages(chatID: String) async throws -> [Message]

    /// Renames a chat, or clears its title with nil (data-and-rest.md section 4.8).
    func renameChat(id: String, title: String?) async throws -> Chat

    /// Pins, keeps, shares, or moves a chat; only the arguments given change
    /// (data-and-rest.md section 4.8).
    func updateChat(
        id: String,
        pinned: Bool?,
        hidden: Bool?,
        shared: Bool?,
        projectID: String?
    ) async throws -> Chat

    /// Asks the Mac to warm the chat's next prompt (data-and-rest.md section 4.16).
    func warmChat(id: String) async throws

    /// Deletes a chat, its messages, and its notes (data-and-rest.md section 4.9).
    func deleteChat(id: String) async throws

    /// Runs one streamed turn (`docs/specs/api.md` section 8).
    func stream(_ request: ChatCompletionRequest) -> AsyncThrowingStream<ChatStreamEvent, Error>
}

/// `ChatsService` over the live data-plane client.
///
/// Its one piece of behavior is draining a paginated listing: it follows `next_cursor`
/// until the listing is exhausted or `maxPages` pages have been read. The cap is a
/// backstop, not a feature: a server that kept minting cursors would otherwise spin
/// this loop forever. A transcript is read forward, oldest first, because that is the
/// order section 4.7 fixes and the order the view renders.
public struct OrchestratorChatsService: ChatsService {
    /// Items requested per page. The contract's ceiling is 200 (section 3.4), and
    /// asking for the ceiling keeps a long transcript to few round trips.
    public static let pageSize = 200

    /// The most pages one listing follows before it stops.
    public static let maxPages = 25

    private let client: OrchestratorClient

    /// Creates the adapter over a data-plane client.
    public init(client: OrchestratorClient) {
        self.client = client
    }

    public func chats() async throws -> [Chat] {
        try await drain { cursor in
            try await client.listChats(visibility: .any, limit: Self.pageSize, cursor: cursor)
        }
    }

    public func projects() async throws -> [Project] {
        try await drain { cursor in
            try await client.listProjects(limit: Self.pageSize, cursor: cursor)
        }
    }

    public func messages(chatID: String) async throws -> [Message] {
        try await drain { cursor in
            try await client.listMessages(chatID: chatID, limit: Self.pageSize, cursor: cursor)
        }
    }

    public func renameChat(id: String, title: String?) async throws -> Chat {
        try await client.renameChat(id: id, title: title)
    }

    public func updateChat(
        id: String,
        pinned: Bool?,
        hidden: Bool?,
        shared: Bool?,
        projectID: String?
    ) async throws -> Chat {
        try await client.updateChat(id: id, pinned: pinned, hidden: hidden, shared: shared, projectID: projectID)
    }

    public func warmChat(id: String) async throws {
        try await client.warmChat(id: id)
    }

    public func deleteChat(id: String) async throws {
        try await client.deleteChat(id: id)
    }

    public func stream(_ request: ChatCompletionRequest) -> AsyncThrowingStream<ChatStreamEvent, Error> {
        client.stream(request)
    }

    /// Reads a paginated listing to its end, or to the page cap.
    ///
    /// - Parameter page: Fetches one page for a cursor (nil for the first page).
    /// - Returns: Every item read, in the endpoint's order.
    private func drain<Item>(
        _ page: (String?) async throws -> Page<Item>
    ) async throws -> [Item] {
        var items: [Item] = []
        var cursor: String?
        for _ in 0 ..< Self.maxPages {
            let current = try await page(cursor)
            items.append(contentsOf: current.items)
            guard let next = current.nextCursor else {
                return items
            }
            cursor = next
        }
        return items
    }
}
