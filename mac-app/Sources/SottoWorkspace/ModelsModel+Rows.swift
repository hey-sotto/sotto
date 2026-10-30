// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import OrchestratorClient

/// What the Models pane lists, derived from the last catalog read.
public extension ModelsModel {
    /// One row per model: the recommended model first, whether or not it is on this
    /// Mac (on a fresh mini it is the one to download), then the model in use when it
    /// is not on this Mac either, then the installed others by tag.
    ///
    /// The model in use always has a row. The server can name one that is not
    /// installed (it was removed, or the configured tag was never pulled), and a pane
    /// that dropped it would name a model in the header that no row accounts for.
    var rows: [ModelRow] {
        var tags: [String] = []
        if let recommended {
            tags.append(recommended)
        }
        let installedTags = installed.map(\.name)
        if let active, !tags.contains(active), !installedTags.contains(active) {
            tags.append(active)
        }
        tags += installedTags.filter { !tags.contains($0) }
        return tags.map { tag in
            let model = installed.first { $0.name == tag }
            return ModelRow(
                tag: tag,
                installed: model,
                isRecommended: tag == recommended,
                isInUse: tag == active,
                evaluation: model?.evaluation
            )
        }
    }

    /// The line naming the model in use, or nil before the first catalog read lands.
    var headerText: String? {
        active.map { "Sotto is using \($0)" }
    }

    /// The open row, or nil. It can be the recommended model when that is not installed.
    var selectedRow: ModelRow? {
        rows.first { $0.tag == selection }
    }
}
