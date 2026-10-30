// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import SottoDesign
import SwiftUI

/// The tint a model's verdict renders in, shared by every surface that shows one.
///
/// Only the code is read here; the sentence is the server's `summary`, shown as sent.
/// A code this build does not know, or no verdict at all, reads muted rather than
/// borrowing a color that claims something the server never said.
public enum VerdictPresentation {
    /// The color for a verdict code.
    ///
    /// - Parameter code: The verdict code, or nil when the model has no evaluation.
    /// - Returns: Teal for a fit model, amber for a weaker one, coral for one that is
    ///   not fit, and slate for no verdict.
    public static func tint(for code: String?) -> Color {
        switch code {
        case "recommended", "comparable", "above":
            SottoColor.teal
        case "weaker":
            SottoColor.amber
        case "not_fit_safety", "not_fit_latency":
            SottoColor.peach
        default:
            SottoColor.slate
        }
    }
}
