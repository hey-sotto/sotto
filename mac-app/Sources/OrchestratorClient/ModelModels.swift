// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import Foundation

/// How an installed model compares with the recommended one (#418).
///
/// The server works the verdict out and writes the sentence; the app shows the
/// `summary` as sent and only reads `verdict` to pick a tint, so the wording and
/// the thresholds live in one place.
public struct ModelEvaluation: Sendable, Decodable, Equatable {
    /// The verdict code: `recommended`, `comparable`, `above`, `weaker`,
    /// `not_fit_safety`, or `not_fit_latency`.
    public let verdict: String
    /// The sentence to show for the verdict.
    public let summary: String

    /// Creates a value. The server mints these; this exists for previews and doubles.
    public init(verdict: String, summary: String) {
        self.verdict = verdict
        self.summary = summary
    }
}

/// One model installed on the mini (`docs/specs/api.md` section 6.1).
///
/// Identified by its backend tag, because that is what the whole management surface
/// keys on: the active pin, the resident set, and the download all name a tag.
public struct InstalledModel: Sendable, Decodable, Identifiable, Equatable {
    public var id: String {
        name
    }

    /// The backend tag, for example `gemma4:26b`.
    public let name: String
    /// On-disk size in bytes, or nil when the backend omits it.
    public let size: Int64?
    /// Last-modified timestamp as the backend renders it, or nil.
    public let modifiedAt: String?
    /// The model's verdict, or nil when it has not been evaluated.
    public let evaluation: ModelEvaluation?

    /// Creates a value. The server mints these; this exists for previews and doubles.
    public init(
        name: String,
        size: Int64? = nil,
        modifiedAt: String? = nil,
        evaluation: ModelEvaluation? = nil
    ) {
        self.name = name
        self.size = size
        self.modifiedAt = modifiedAt
        self.evaluation = evaluation
    }

    private enum CodingKeys: String, CodingKey {
        case name
        case size
        case modifiedAt = "modified_at"
        case evaluation
    }
}

/// One model currently resident in memory on the mini (api.md section 6.1).
///
/// Residency is the latency story: a turn against a resident model skips the cold
/// load, which is the whole reason the active model is pinned.
public struct ResidentModel: Sendable, Decodable, Identifiable, Equatable {
    public var id: String {
        name
    }

    /// The backend tag loaded in memory.
    public let name: String
    /// Bytes resident, or nil when the backend omits it.
    public let sizeVRAM: Int64?
    /// When the model unloads. A pinned model reports a far-future value, nil when
    /// the backend omits it.
    public let expiresAt: String?

    /// Creates a value. The server mints these; this exists for previews and doubles.
    public init(name: String, sizeVRAM: Int64? = nil, expiresAt: String? = nil) {
        self.name = name
        self.sizeVRAM = sizeVRAM
        self.expiresAt = expiresAt
    }

    private enum CodingKeys: String, CodingKey {
        case name
        case sizeVRAM = "size_vram"
        case expiresAt = "expires_at"
    }
}

/// The `GET /v1/models` body (api.md section 6.1).
///
/// Deliberately not OpenAI's `{"object": "list", "data": [...]}`: this shape carries
/// the model in use, the recommended one, and the resident set, which are exactly what
/// a picker needs and what the OpenAI shape has nowhere to put.
public struct ModelCatalog: Sendable, Decodable, Equatable {
    /// Every installed model.
    public let models: [InstalledModel]
    /// The model every turn runs on. Always a tag, whether or not it is installed.
    public let active: String
    /// The recommended model's tag, which may not be installed on this Mac.
    public let recommended: String
    /// Where the full model comparison is published.
    public let evaluationsURL: URL
    /// The models currently resident.
    public let loaded: [ResidentModel]

    /// Creates a catalog value, for a preview or a double.
    public init(
        models: [InstalledModel] = [],
        active: String,
        recommended: String,
        evaluationsURL: URL,
        loaded: [ResidentModel] = []
    ) {
        self.models = models
        self.active = active
        self.recommended = recommended
        self.evaluationsURL = evaluationsURL
        self.loaded = loaded
    }

    private enum CodingKeys: String, CodingKey {
        case models
        case active
        case recommended
        case evaluationsURL = "evaluations_url"
        case loaded
    }
}

/// One line of `POST /v1/models/pull` progress (api.md section 6.1).
///
/// The orchestrator forwards the backend's own newline-delimited objects, so the
/// only fields guaranteed present are `status` and, while bytes are moving, the
/// `total` / `completed` pair. A failure arrives here as a terminal `error` status
/// rather than as an HTTP error, so a client draining the stream always sees a clean
/// end (api.md 6.1) and the surface can say what went wrong on the same row.
public struct ModelPullProgress: Sendable, Decodable, Equatable {
    /// The backend status word, for example `pulling manifest` or `success`.
    public let status: String
    /// Total bytes for the layer being transferred, or nil when none is moving.
    public let total: Int64?
    /// Bytes transferred so far, or nil when none is moving.
    public let completed: Int64?
    /// The failure detail on an `error` line, or nil.
    public let error: String?

    /// Creates a progress value, for a preview or a double.
    public init(status: String, total: Int64? = nil, completed: Int64? = nil, error: String? = nil) {
        self.status = status
        self.total = total
        self.completed = completed
        self.error = error
    }

    /// The status word a finished download reports.
    public static let completeStatus = "success"
    /// The status word the orchestrator uses for a terminal failure.
    public static let failureStatus = "error"

    private enum CodingKeys: String, CodingKey {
        case status
        case total
        case completed
        case error
    }

    /// Decodes one progress line, treating a bare `error` as a failure line.
    ///
    /// The orchestrator forwards the backend's own objects verbatim and only
    /// synthesizes a `{"status": "error"}` for a failure it saw itself, so a
    /// mid-stream backend failure can arrive as an `error` with no `status` at all.
    /// Requiring the status would drop exactly the line that says what went wrong.
    public init(from decoder: Decoder) throws {
        let container = try decoder.container(keyedBy: CodingKeys.self)
        error = try container.decodeIfPresent(String.self, forKey: .error)
        total = try container.decodeIfPresent(Int64.self, forKey: .total)
        completed = try container.decodeIfPresent(Int64.self, forKey: .completed)
        if let status = try container.decodeIfPresent(String.self, forKey: .status) {
            self.status = status
        } else if error != nil {
            status = ModelPullProgress.failureStatus
        } else {
            throw DecodingError.keyNotFound(
                CodingKeys.status,
                DecodingError.Context(
                    codingPath: container.codingPath,
                    debugDescription: "a progress line carries neither a status nor an error"
                )
            )
        }
    }

    /// Whether this line ends the download successfully.
    public var isComplete: Bool {
        status == ModelPullProgress.completeStatus
    }

    /// Whether this line ends the download with a failure.
    public var isFailure: Bool {
        status == ModelPullProgress.failureStatus
    }

    /// How far along the current transfer is, or nil when nothing measurable is moving.
    ///
    /// Nil rather than zero for an absent or zero total: the manifest, verify, and
    /// write phases report no byte counts at all, and rendering them as 0% would claim
    /// a measurement the backend never made (and divide by zero to do it).
    public var fraction: Double? {
        guard let total, total > 0, let completed else {
            return nil
        }
        return min(1, Double(completed) / Double(total))
    }
}

/// The `POST /v1/models/active` body (api.md section 6.1). The tag is required: a
/// missing, null, or blank model is a `422`.
struct ActiveModelBody: Encodable {
    let model: String
}

/// The `POST /v1/models/active` response body (api.md section 6.1): the model now in use.
struct ActiveModelResponse: Decodable {
    let active: String
}

/// The `POST /v1/models/pull` body (api.md section 6.1).
struct ModelPullBody: Encodable {
    let model: String
}
