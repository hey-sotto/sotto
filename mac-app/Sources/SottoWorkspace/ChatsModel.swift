// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import Combine
import Foundation
import OrchestratorClient

/// The view model behind the Chats pane: the chat list, the open transcript, the
/// draft, and one streamed turn at a time.
///
/// It owns exactly the state the pane renders and talks to the orchestrator only
/// through `ChatsService`, so the whole surface is driven by a scripted double in the
/// unit gate.
///
/// **Adopting the server's chat id.** A turn sent with no `chat_id` makes the server
/// create the chat and echo its id in the response headers (`docs/specs/api.md`
/// section 7.3 rule 3, 7.4). This model adopts that id from the stream's opening
/// `routing` event, so the next turn continues the same conversation. Dropping it is
/// exactly the orphan-chat bug the phone had (#248): every turn would strand a fresh
/// single-turn chat in the recents list.
///
/// **One turn at a time.** The in-flight turn runs in an owned task carrying a token.
/// A stale task (one the human stopped, or one whose chat was closed) only writes the
/// terminal bookkeeping when its token is still current, so it can never mark a newer
/// turn as finished.
@MainActor
public final class ChatsModel: ObservableObject {
    /// The tier alias every turn from this surface requests (`docs/specs/api.md`
    /// section 6). `sotto-auto` lets the orchestrator route by complexity and echoes
    /// the tier it actually used, which is the honest default for a desktop chat.
    public nonisolated static let defaultModelAlias = "sotto-auto"

    /// The chat list, most recent first.
    @Published public private(set) var chats: [Chat] = []
    /// The open chat, or nil for a new chat that has not been sent yet.
    @Published public private(set) var selection: String?
    /// The open chat's owning project, or nil when it has none (or none is known).
    ///
    /// A turn must carry this alongside the chat id: the server validates the chat
    /// *under the resolved project* and answers `404 chat_not_found` when they do not
    /// match (`docs/specs/api.md` section 7.3 rule 4). Sending a chat id alone would
    /// therefore fail for every chat outside the server's default project, and the
    /// list this pane shows is unfiltered.
    @Published public private(set) var selectedProjectID: String?
    /// The open conversation, oldest first.
    @Published public private(set) var transcript: [TranscriptEntry] = []
    /// What the surface is doing.
    @Published public private(set) var phase: ChatsPhase = .idle
    /// The last failure, in words safe to show, or nil.
    @Published public private(set) var errorMessage: String?
    /// The compose box's text.
    @Published public var draft = ""

    /// The model alias sent with each turn.
    public let modelAlias: String

    private let service: ChatsService
    private var turnToken = 0
    private var loadToken = 0
    private var localEntryCount = 0
    private var streamingReplyID: String?
    private var hasOpenedInitialChat = false

    /// The in-flight turn. Internal (not private) so a test can await it.
    private(set) var turnTask: Task<Void, Never>?

    /// Creates the model.
    ///
    /// - Parameters:
    ///   - service: The data-plane seam.
    ///   - modelAlias: The tier alias each turn requests.
    public init(service: ChatsService, modelAlias: String = ChatsModel.defaultModelAlias) {
        self.service = service
        self.modelAlias = modelAlias
    }

    /// Whether a turn can be sent right now.
    ///
    /// Idle, not merely "not streaming": a turn started while a transcript is still
    /// loading would be erased by that load's own assignment when it lands, and its
    /// reply would stream into a transcript nobody can see.
    public var canSend: Bool {
        phase == .idle && !draft.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
    }

    // MARK: - Loading

    /// Loads the chat list and opens the most recent chat.
    ///
    /// Safe to call again (the pane's `task` runs it on appear): it never clobbers an
    /// open chat or an in-flight turn, it only refreshes the list around them.
    public func load() async {
        let owned = phase == .idle
        if owned {
            phase = .loading
        }
        let listed = await refreshChats()
        // Only the phase this call set is the phase this call may clear, so a refresh
        // can never report a turn or another load as finished.
        if owned, phase == .loading {
            phase = .idle
        }
        guard listed, phase == .idle else {
            return
        }
        if let selection, !chats.contains(where: { $0.id == selection }) {
            // The open chat is gone server-side (deleted from the phone, say).
            await select(nil)
        } else if !hasOpenedInitialChat, selection == nil, let newest = chats.first {
            // Once only. Switching sidebar sections rebuilds the pane and runs this
            // again, and reopening the most recent chat then would quietly throw away
            // the new chat (and the half-typed draft) the user had just started.
            hasOpenedInitialChat = true
            await select(newest.id)
        }
    }

    /// Opens a chat and loads its transcript, or opens a new, unsaved chat with nil.
    ///
    /// Switching chats stops an in-flight turn: its reply belongs to the conversation
    /// the user just left, and the partial text is already persisted server-side
    /// (`docs/specs/data-and-rest.md` section 6 records the user turn before
    /// generation), so nothing is lost that reopening the chat will not show.
    public func select(_ chatID: String?) async {
        cancelTurn()
        selection = chatID
        selectedProjectID = chats.first { $0.id == chatID }?.projectID
        transcript = []
        errorMessage = nil
        loadToken += 1
        let token = loadToken
        guard let chatID else {
            // Closing the chat fetches nothing, so it must settle the phase itself: a
            // load it just superseded returns without restoring one, and the composer
            // would stay disabled with nothing left in flight to re-enable it.
            phase = .idle
            return
        }
        phase = .loading
        do {
            let entries = try await service.messages(chatID: chatID).map(TranscriptEntry.init)
            // A second click while this one was in flight owns the surface now, and
            // its transcript must not be overwritten by this late answer.
            guard token == loadToken else {
                return
            }
            transcript = entries
        } catch {
            guard token == loadToken else {
                return
            }
            report(error)
        }
        phase = .idle
    }

    /// Opens a new, unsaved chat. The server mints its id on the first turn.
    public func startNewChat() {
        cancelTurn()
        selection = nil
        selectedProjectID = nil
        transcript = []
        draft = ""
        errorMessage = nil
        loadToken += 1
        phase = .idle
    }

    // MARK: - Sending a turn

    /// Sends the draft as one streamed turn.
    ///
    /// A no-op on a blank draft, or while anything else is in flight, so a double
    /// return key cannot start two turns and a turn cannot race a transcript load.
    public func send() {
        let text = draft.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !text.isEmpty, phase == .idle else {
            return
        }
        draft = ""
        errorMessage = nil

        // The history is read before the new entries are appended, then the new user
        // turn is added once: the orchestrator builds its context from the request's
        // `messages` (api.md section 5.1), so the client owns the conversation.
        let messages = conversationHistory() + [ChatCompletionMessage.user(text)]
        transcript.append(TranscriptEntry(id: nextLocalID(), author: .user, text: text))
        let replyID = nextLocalID()
        transcript.append(TranscriptEntry(id: replyID, author: .assistant, text: "", isStreaming: true))

        let request = ChatCompletionRequest(
            model: modelAlias,
            messages: messages,
            projectID: selectedProjectID,
            chatID: selection
        )
        turnToken += 1
        let token = turnToken
        streamingReplyID = replyID
        phase = .streaming
        turnTask = Task { [weak self] in
            await self?.runTurn(request, replyID: replyID, token: token)
        }
    }

    /// Stops the in-flight turn, keeping whatever text already arrived.
    ///
    /// The terminal bookkeeping happens here rather than in the task, and the turn
    /// token is bumped, so the surface is settled the moment the human clicks Stop and
    /// the abandoned task can no longer write to it.
    public func cancelTurn() {
        guard let task = turnTask else {
            return
        }
        turnTask = nil
        turnToken += 1
        task.cancel()
        if let replyID = streamingReplyID {
            finishReply(replyID)
            streamingReplyID = nil
        }
        if phase == .streaming {
            phase = .idle
        }
    }

    /// Drives one streamed turn into the transcript.
    private func runTurn(_ request: ChatCompletionRequest, replyID: String, token: Int) async {
        do {
            for try await event in service.stream(request) {
                // Checked per event, not once at the end: a stream buffers, so a Stop
                // or a chat switch can be followed by events that were already queued,
                // and applying one would write into a conversation nobody is looking at.
                guard token == turnToken else {
                    return
                }
                apply(event, to: replyID)
            }
        } catch is CancellationError {
            // The human stopped the turn. What arrived stays; it is not an error.
        } catch {
            report(error)
        }
        guard token == turnToken else {
            // A newer turn (or a Stop) owns the surface now; leave its state alone.
            return
        }
        streamingReplyID = nil
        finishReply(replyID)
        phase = .idle
        guard !Task.isCancelled else {
            return
        }
        // The list may have gained the chat the server just created, or a title it
        // generated for it, so it is re-read once the turn settles.
        _ = await refreshChats()
    }

    /// Applies one stream event to the open transcript.
    private func apply(_ event: ChatStreamEvent, to replyID: String) {
        switch event {
        case let .routing(projectID, chatID):
            if let chatID, chatID != selection {
                selection = chatID
            }
            if let projectID {
                selectedProjectID = projectID
            }
        case let .delta(text):
            guard let index = transcript.firstIndex(where: { $0.id == replyID }) else {
                return
            }
            transcript[index].text += text
        case .role, .finished, .usage, .artifact:
            // The role is already known (the entry was created as the assistant's),
            // the finish reason and usage are accounting, and an artifact is the
            // memory-capture proposal, which the Memory surface owns, not this one.
            break
        }
    }

    /// Settles the reply line: a reply that never produced a token is removed rather
    /// than left as an empty bubble under the error banner.
    private func finishReply(_ replyID: String) {
        guard let index = transcript.firstIndex(where: { $0.id == replyID }) else {
            return
        }
        if transcript[index].text.isEmpty {
            transcript.remove(at: index)
        } else {
            transcript[index].isStreaming = false
        }
    }

    /// The conversation so far, as completion messages.
    ///
    /// Only the user and assistant lines are sent back. A stored `system` message
    /// would duplicate the system block the orchestrator assembles itself
    /// (`docs/specs/agent-loop.md` section on assembly), and a `tool` message needs
    /// the tool-call metadata this surface does not carry, so replaying one bare
    /// would be a malformed turn rather than a faithful one.
    private func conversationHistory() -> [ChatCompletionMessage] {
        transcript.compactMap { entry in
            guard entry.author.isConversational, !entry.text.isEmpty else {
                return nil
            }
            return ChatCompletionMessage(role: entry.author.role, content: entry.text)
        }
    }

    // MARK: - Managing chats

    /// Deletes a chat, closing it first when it is the open one.
    public func delete(chatID: String) async {
        do {
            try await service.deleteChat(id: chatID)
        } catch {
            report(error)
            return
        }
        chats.removeAll { $0.id == chatID }
        if selection == chatID {
            await select(nil)
        }
    }

    /// Renames a chat, or clears its title when the new one is blank.
    ///
    /// Blank collapses to nil rather than being stored: the contract allows a
    /// zero-length title (section 4.8), but an "untitled" chat and one titled with a
    /// space should not be two different states in the list.
    public func rename(chatID: String, title: String?) async {
        let trimmed = title?.trimmingCharacters(in: .whitespacesAndNewlines)
        let resolved = (trimmed?.isEmpty ?? true) ? nil : trimmed
        do {
            let updated = try await service.renameChat(id: chatID, title: resolved)
            guard let index = chats.firstIndex(where: { $0.id == chatID }) else {
                return
            }
            chats[index] = updated
        } catch {
            report(error)
        }
    }

    // MARK: - Plumbing

    /// Re-reads the chat list.
    ///
    /// - Returns: Whether the listing succeeded.
    @discardableResult private func refreshChats() async -> Bool {
        do {
            chats = try await service.chats()
            return true
        } catch {
            report(error)
            return false
        }
    }

    /// A stable id for a line the server has not minted an id for yet.
    private func nextLocalID() -> String {
        localEntryCount += 1
        return "local-\(localEntryCount)"
    }

    /// Records a failure in words the pane can show.
    private func report(_ error: Error) {
        errorMessage = ChatsModel.describe(error)
    }

    /// Renders one failure as a single readable line.
    ///
    /// The orchestrator's envelope carries the message worth showing
    /// (`docs/specs/api.md` section 9); anything else falls back to the error's own
    /// description rather than inventing wording for it.
    static func describe(_ error: Error) -> String {
        switch error {
        case let OrchestratorError.api(_, message, _, _, _):
            message
        case let OrchestratorError.transport(detail):
            "Could not reach the brain: \(detail)"
        case let OrchestratorError.malformedResponse(detail):
            "The brain answered in an unexpected shape: \(detail)"
        case OrchestratorError.truncatedStream:
            "The reply stopped before it finished."
        default:
            String(describing: error)
        }
    }
}
