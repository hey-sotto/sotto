// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import Foundation

/// One message in a completion request or response (`docs/specs/api.md` section 5).
public struct ChatCompletionMessage: Sendable, Codable, Equatable {
    /// The author role.
    public let role: String
    /// The textual content.
    public let content: String

    /// Creates a message.
    public init(role: String, content: String) {
        self.role = role
        self.content = content
    }

    /// A user turn.
    public static func user(_ content: String) -> ChatCompletionMessage {
        ChatCompletionMessage(role: "user", content: content)
    }

    /// An assistant turn.
    public static func assistant(_ content: String) -> ChatCompletionMessage {
        ChatCompletionMessage(role: "assistant", content: content)
    }

    /// A system instruction.
    public static func system(_ content: String) -> ChatCompletionMessage {
        ChatCompletionMessage(role: "system", content: content)
    }
}

/// A request to `POST /v1/chat/completions` (api.md sections 5.1 and 7).
///
/// `stream` is not set here: the client sets it per call, so one request value can
/// be sent either way and the two paths cannot disagree with the endpoint they use.
public struct ChatCompletionRequest: Sendable, Equatable {
    /// The model to run, always `"sotto"` (api.md section 6). The server answers
    /// `404 model_not_found` for anything else and picks the backend tag itself.
    public var model: String
    /// The conversation to complete.
    public var messages: [ChatCompletionMessage]
    /// Sampling temperature, or nil for the backend default.
    public var temperature: Double?
    /// Nucleus-sampling mass, or nil for the backend default.
    public var topP: Double?
    /// Upper bound on generated tokens, or nil for the backend default.
    public var maxTokens: Int?
    /// Up to four stop sequences, or nil.
    public var stop: [String]?
    /// Sotto routing extension: the owning project (api.md section 7).
    public var projectID: String?
    /// Sotto routing extension: the target chat (api.md section 7).
    public var chatID: String?
    /// When false the turn is not recorded (api.md section 7.5). Nil leaves the
    /// stateful default, which is what every Sotto surface wants.
    public var store: Bool?
    /// Ask for the trailing usage-only chunk on a streamed turn (api.md 8.5).
    public var includeUsage: Bool

    /// Creates a completion request.
    public init(
        model: String,
        messages: [ChatCompletionMessage],
        temperature: Double? = nil,
        topP: Double? = nil,
        maxTokens: Int? = nil,
        stop: [String]? = nil,
        projectID: String? = nil,
        chatID: String? = nil,
        store: Bool? = nil,
        includeUsage: Bool = false
    ) {
        self.model = model
        self.messages = messages
        self.temperature = temperature
        self.topP = topP
        self.maxTokens = maxTokens
        self.stop = stop
        self.projectID = projectID
        self.chatID = chatID
        self.store = store
        self.includeUsage = includeUsage
    }
}

/// The streaming knobs of a completion request (api.md section 8.5). A file-scope
/// type rather than a nested one so its `CodingKeys` stays inside the one-level
/// nesting the lint config allows.
struct StreamOptionsBody: Encodable {
    let includeUsage: Bool

    private enum CodingKeys: String, CodingKey {
        case includeUsage = "include_usage"
    }
}

/// The wire body of a completion request, with `stream` resolved by the caller.
struct ChatCompletionRequestBody: Encodable {
    let model: String
    let messages: [ChatCompletionMessage]
    let stream: Bool
    let streamOptions: StreamOptionsBody?
    let temperature: Double?
    let topP: Double?
    let maxTokens: Int?
    let stop: [String]?
    let projectID: String?
    let chatID: String?
    let store: Bool?

    private enum CodingKeys: String, CodingKey {
        case model
        case messages
        case stream
        case streamOptions = "stream_options"
        case temperature
        case topP = "top_p"
        case maxTokens = "max_tokens"
        case stop
        case projectID = "project_id"
        case chatID = "chat_id"
        case store
    }

    /// Renders a request for one transport mode.
    ///
    /// - Parameters:
    ///   - request: The caller's request value.
    ///   - stream: Whether this call is the SSE one.
    init(_ request: ChatCompletionRequest, stream: Bool) {
        model = request.model
        messages = request.messages
        self.stream = stream
        streamOptions = stream && request.includeUsage ? StreamOptionsBody(includeUsage: true) : nil
        temperature = request.temperature
        topP = request.topP
        maxTokens = request.maxTokens
        stop = request.stop
        projectID = request.projectID
        chatID = request.chatID
        store = request.store
    }
}

/// Token accounting for a turn (api.md section 8.5).
public struct TokenUsage: Sendable, Decodable, Equatable {
    /// Tokens consumed by the prompt.
    public let promptTokens: Int
    /// Tokens produced in the completion.
    public let completionTokens: Int
    /// The sum of both.
    public let totalTokens: Int

    /// Creates a usage value.
    public init(promptTokens: Int, completionTokens: Int, totalTokens: Int) {
        self.promptTokens = promptTokens
        self.completionTokens = completionTokens
        self.totalTokens = totalTokens
    }

    private enum CodingKeys: String, CodingKey {
        case promptTokens = "prompt_tokens"
        case completionTokens = "completion_tokens"
        case totalTokens = "total_tokens"
    }
}

/// One choice of an aggregated completion.
public struct ChatCompletionChoice: Sendable, Decodable, Equatable {
    /// Position in the choices list.
    public let index: Int
    /// The generated message.
    public let message: ChatCompletionMessage
    /// Why generation stopped.
    public let finishReason: String?

    private enum CodingKeys: String, CodingKey {
        case index
        case message
        case finishReason = "finish_reason"
    }
}

/// The aggregated (non-streamed) completion response (api.md section 5.2).
///
/// `projectID` and `chatID` are the resolved routing ids the server echoes so the
/// caller can persist the binding (api.md section 7.4). A turn sent with no
/// `chat_id` gets a freshly created chat, and a caller that drops the echoed id
/// would strand a new orphan chat on every turn. Both are optional here: `chatID`
/// is null for a `store: false` turn that resolved no chat (7.5), and treating a
/// missing `projectID` as decodable keeps a stock-OpenAI-shaped body readable.
public struct ChatCompletion: Sendable, Decodable, Equatable {
    /// Unique id for this completion.
    public let id: String
    /// The backend tag that served it, for example `gemma4:26b-mlx`.
    public let model: String
    /// Unix timestamp (seconds) when it was created.
    public let created: Int
    /// The generated choices.
    public let choices: [ChatCompletionChoice]
    /// Token accounting, when the backend reported it.
    public let usage: TokenUsage?
    /// The resolved owning project (api.md section 7.4).
    public let projectID: String?
    /// The resolved chat, or nil for a turn that resolved none (api.md 7.5).
    public let chatID: String?

    private enum CodingKeys: String, CodingKey {
        case id
        case model
        case created
        case choices
        case usage
        case projectID = "project_id"
        case chatID = "chat_id"
    }
}

/// The incremental payload of one streamed choice (api.md section 8.3).
struct ChunkDelta: Decodable {
    let role: String?
    let content: String?
}

/// One choice of a streamed chunk.
struct ChunkChoice: Decodable {
    let delta: ChunkDelta?
    let finishReason: String?

    private enum CodingKeys: String, CodingKey {
        case delta
        case finishReason = "finish_reason"
    }
}

/// One streamed `chat.completion.chunk` (api.md section 8.3).
struct ChatCompletionChunk: Decodable {
    let object: String?
    /// The backend tag that served the turn (api.md section 6).
    let model: String?
    let choices: [ChunkChoice]?
    let usage: TokenUsage?
}

/// What a streamed turn emits, in the order the contract fixes (api.md section 8.3).
///
/// The five-step sequence is: a role-first chunk, zero or more content deltas, one
/// terminal chunk carrying a finish reason, an optional usage-only chunk, then the
/// `[DONE]` sentinel (which ends the stream rather than producing an event). An
/// out-of-band artifact (the memory-capture proposals of `docs/specs/memory.md`
/// section 7) may trail the turn, and rides `artifact`.
public enum ChatStreamEvent: Sendable, Equatable {
    /// The resolved routing ids, read from the response headers before the first
    /// event (api.md section 7.4). Emitted first, and only when the server echoed
    /// at least one of them. A caller that persists chats must record `chatID`, or
    /// the next turn strands another freshly created chat.
    case routing(projectID: String?, chatID: String?)
    /// The backend tag the server answered with (api.md section 6), from the first
    /// chunk that names one. Emitted at most once per turn, before that chunk's other
    /// events, so a caller can show the model that actually answered.
    case served(model: String)
    /// The opening chunk announcing the author role.
    case role(String)
    /// One content fragment. Concatenated, the fragments are the full reply.
    case delta(String)
    /// The terminal chunk's finish reason.
    case finished(reason: String)
    /// The optional usage-only chunk.
    case usage(TokenUsage)
    /// An out-of-band object trailing the turn, by its `object` discriminator and
    /// its raw JSON, so a new artifact type does not need a client change to arrive.
    case artifact(object: String, payload: Data)
}
