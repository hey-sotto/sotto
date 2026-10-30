// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import OrchestratorClient

/// One model the Models pane lists, with what the pane says about it.
///
/// A row can stand for a model that is not on this Mac: the recommended one is always
/// listed, so a fresh mini shows what to download.
public struct ModelRow: Identifiable, Equatable, Sendable {
    /// The backend tag.
    public let tag: String
    /// The installed model, or nil when the recommended model is not on this Mac.
    public let installed: InstalledModel?
    /// Whether this is the recommended model.
    public let isRecommended: Bool
    /// Whether every turn runs on this model.
    public let isInUse: Bool
    /// How the model compares with the recommended one, or nil when not evaluated.
    public let evaluation: ModelEvaluation?

    public var id: String {
        tag
    }

    /// The verdict line the row shows: the server's own sentence when there is one.
    public var verdictLine: String {
        guard installed != nil else {
            return "Not installed"
        }
        return evaluation?.summary ?? "Not evaluated"
    }
}
