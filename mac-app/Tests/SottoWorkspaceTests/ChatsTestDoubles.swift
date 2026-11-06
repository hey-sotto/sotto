// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import Foundation
import OrchestratorClient
@testable import SottoWorkspace
import Testing

// Test doubles shared across the Chats test cases. They are `internal` (not `private`)
// so any file in this target can use them.

/// Spins the main actor until `condition` holds.
///
/// Bounded: a race test that never converges records an issue instead of hanging the
/// gate, which is the difference between a red build and a stuck CI runner.
@MainActor func waitUntil(
    _ what: String,
    _ condition: () -> Bool,
    sourceLocation: SourceLocation = #_sourceLocation
) async {
    for _ in 0 ..< 5000 {
        if condition() {
            return
        }
        await Task.yield()
    }
    Issue.record("timed out waiting for \(what)", sourceLocation: sourceLocation)
}

/// Yields the main actor enough times for any pending task continuation to run.
///
/// Used after driving a stream that the model should be ignoring: there is no state
/// change to wait for, so the test has to give the abandoned task its chance to
/// misbehave before asserting that it did not.
@MainActor func settle() async {
    for _ in 0 ..< 50 {
        await Task.yield()
    }
}

/// Records the served models a Chats model reports.
@MainActor
final class RecordingServedModelSink: ServedModelSink {
    private(set) var reports: [String] = []

    func report(_ model: String) {
        reports.append(model)
    }
}

/// A scripted `ChatsService`: the whole Chats surface with no orchestrator.
///
/// `@unchecked Sendable`. `ChatsModel.load` reads `chats()` and `projects()` together, so
/// those two calls (and the fields they touch) go through `lock`; every other call comes
/// from `ChatsModel` one at a time, so its accesses are serialized by the main actor.
final class FakeChatsService: ChatsService, @unchecked Sendable {
    /// What `chats()` answers.
    var chats: [Chat] = []
    /// What `messages(chatID:)` answers, by chat id.
    var messages: [String: [Message]] = [:]
    /// Fails the next `chats()` call.
    var chatsFailure: Error?
    /// Fails the next `messages(chatID:)` call.
    var messagesFailure: Error?
    /// Fails the next `deleteChat(id:)` call.
    var deleteFailure: Error?
    /// The chat `renameChat` answers with, or nil to echo a renamed copy.
    var renamed: Chat?
    /// Fails the next `renameChat` call.
    var renameFailure: Error?
    /// The events a scripted stream yields before finishing.
    var events: [ChatStreamEvent] = []
    /// The error a scripted stream finishes with, or nil for a clean finish.
    var streamFailure: Error?
    /// When true `stream` parks and hands its continuation to the test instead of
    /// replaying `events`, so a test can drive a turn one event at a time.
    var parksStream = false
    /// When true `messages(chatID:)` parks until `releaseMessages()` is called, so a
    /// test can act while a transcript is still loading.
    var parksMessages = false

    /// What `projects()` answers.
    var projects: [Project] = []
    /// Fails every `projects()` call while set.
    var projectsFailure: Error?
    /// Fails the next `updateChat` call.
    var updateFailure: Error?
    /// Fails every `warmChat` call.
    var warmFailure: Error?

    /// When true `chats()` does not answer until `projects()` has been called, so a test
    /// can tell a load that reads both together from one that reads them in turn.
    var chatsWaitsForProjects = false
    /// Whether `projects()` had started by the time a waiting `chats()` answered.
    private(set) var projectsStartedBeforeChatsAnswered = false

    private var messagesGate: CheckedContinuation<Void, Never>?
    private let lock = NSLock()
    private var chatsCallCount = 0
    private var projectsCallCount = 0

    var chatsCalls: Int {
        lock.withLock { chatsCallCount }
    }

    var projectsCalls: Int {
        lock.withLock { projectsCallCount }
    }

    private(set) var messageRequests: [String] = []
    private(set) var deleted: [String] = []
    private(set) var renames: [(id: String, title: String?)] = []
    private(set) var streamed: [ChatCompletionRequest] = []
    private(set) var parked: AsyncThrowingStream<ChatStreamEvent, Error>.Continuation?
    private(set) var updates: [ChatUpdate] = []
    private(set) var warmed: [String] = []

    func chats() async throws -> [Chat] {
        lock.withLock { chatsCallCount += 1 }
        if chatsWaitsForProjects {
            // Bounded, so a model that never reads the projects fails the test instead of
            // hanging it.
            var spins = 0
            while projectsCalls == 0, spins < 5000 {
                spins += 1
                await Task.yield()
            }
            lock.withLock { projectsStartedBeforeChatsAnswered = projectsCallCount > 0 }
        }
        return try lock.withLock {
            if let chatsFailure {
                throw chatsFailure
            }
            return chats
        }
    }

    func messages(chatID: String) async throws -> [Message] {
        messageRequests.append(chatID)
        if parksMessages {
            await withCheckedContinuation { messagesGate = $0 }
        }
        if let messagesFailure {
            throw messagesFailure
        }
        return messages[chatID] ?? []
    }

    /// Lets a parked `messages(chatID:)` call finish.
    func releaseMessages() {
        messagesGate?.resume()
        messagesGate = nil
    }

    func renameChat(id: String, title: String?) async throws -> Chat {
        renames.append((id: id, title: title))
        if let renameFailure {
            throw renameFailure
        }
        if let renamed {
            return renamed
        }
        return Chat(id: id, projectID: nil, title: title, createdAt: 0)
    }

    func projects() async throws -> [Project] {
        try lock.withLock {
            projectsCallCount += 1
            if let projectsFailure {
                throw projectsFailure
            }
            return projects
        }
    }

    func updateChat(
        id: String,
        pinned: Bool?,
        hidden: Bool?,
        shared: Bool?,
        projectID: String?
    ) async throws -> Chat {
        updates.append(ChatUpdate(id: id, pinned: pinned, hidden: hidden, shared: shared, projectID: projectID))
        if let updateFailure {
            throw updateFailure
        }
        guard let index = chats.firstIndex(where: { $0.id == id }) else {
            throw FakeChatsFailure.boom
        }
        let current = chats[index]
        let moved = projectID.map { $0 != current.projectID } ?? false
        let updated = Chat(
            id: current.id,
            projectID: projectID ?? current.projectID,
            title: current.title,
            createdAt: current.createdAt,
            origin: current.origin,
            hidden: hidden ?? current.hidden,
            pinned: pinned ?? current.pinned,
            shared: shared ?? (moved ? false : current.shared),
            lastActivityAt: current.lastActivityAt,
            userTurns: current.userTurns
        )
        chats[index] = updated
        return updated
    }

    func warmChat(id: String) async throws {
        warmed.append(id)
        if let warmFailure {
            throw warmFailure
        }
    }

    func deleteChat(id: String) async throws {
        deleted.append(id)
        if let deleteFailure {
            throw deleteFailure
        }
        chats.removeAll { $0.id == id }
    }

    func stream(_ request: ChatCompletionRequest) -> AsyncThrowingStream<ChatStreamEvent, Error> {
        streamed.append(request)
        return AsyncThrowingStream { continuation in
            guard !parksStream else {
                parked = continuation
                return
            }
            for event in events {
                continuation.yield(event)
            }
            if let streamFailure {
                continuation.finish(throwing: streamFailure)
            } else {
                continuation.finish()
            }
        }
    }
}

/// One `updateChat` call a fake recorded.
struct ChatUpdate: Equatable {
    let id: String
    var pinned: Bool?
    var hidden: Bool?
    var shared: Bool?
    var projectID: String?
}

/// A failure a fake can be scripted with, distinct from `OrchestratorError` so a test
/// can tell "the seam failed" from "the contract failed".
enum FakeChatsFailure: Error, Equatable {
    case boom
}

/// Builds a chat value for a test or a preview.
///
/// The last activity defaults to the creation time, which is what the server reports
/// for a chat before its first turn.
func makeChat(
    _ id: String,
    title: String? = nil,
    createdAt: Double = 0,
    projectID: String? = nil,
    hidden: Bool = false,
    pinned: Bool = false,
    shared: Bool = false,
    lastActivityAt: Double? = nil
) -> Chat {
    Chat(
        id: id,
        projectID: projectID,
        title: title,
        createdAt: createdAt,
        origin: hidden ? "wake" : "app",
        hidden: hidden,
        pinned: pinned,
        shared: shared,
        lastActivityAt: lastActivityAt
    )
}

/// Builds a stored message value for a test or a preview.
func makeMessage(
    _ id: String,
    chatID: String,
    role: String,
    content: String,
    createdAt: Double = 0
) -> Message {
    Message(id: id, chatID: chatID, role: role, content: content, createdAt: createdAt)
}

/// An `HTTPTransport` that answers each request from a scripted queue, recording the
/// URLs and verbs it was asked for so a test can assert on cursor following and on
/// which REST route a call actually reached.
final class ScriptedTransport: HTTPTransport, @unchecked Sendable {
    private var bodies: [Data]
    /// Lines a `stream` call replays, in order. Empty by default: most callers only
    /// exercise `send`.
    var streamLines: [String] = []
    private(set) var urls: [URL] = []
    private(set) var methods: [String] = []

    /// Creates a transport that answers requests with `bodies`, in order.
    init(bodies: [Data]) {
        self.bodies = bodies
    }

    /// Creates a transport that answers requests with `payloads` encoded as UTF-8.
    convenience init(json payloads: [String]) {
        self.init(bodies: payloads.map { Data($0.utf8) })
    }

    func send(_ request: URLRequest) async throws -> HTTPBodyResponse {
        if let url = request.url {
            urls.append(url)
        }
        methods.append(request.httpMethod ?? "")
        guard !bodies.isEmpty else {
            return HTTPBodyResponse(status: 204, body: Data())
        }
        return HTTPBodyResponse(status: 200, body: bodies.removeFirst())
    }

    func stream(_ request: URLRequest) async throws -> HTTPLineStream {
        if let url = request.url {
            urls.append(url)
        }
        methods.append(request.httpMethod ?? "")
        let lines = streamLines
        return HTTPLineStream(status: 200, lines: AsyncThrowingStream { continuation in
            for line in lines {
                continuation.yield(line)
            }
            continuation.finish()
        })
    }
}
