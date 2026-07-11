// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import SottoDesign
import SwiftUI

/// A single muted line centered on the canvas, for an empty detail column or a
/// "select something" hint.
public struct WorkspacePrompt: View {
    private let text: String

    /// Creates a prompt.
    ///
    /// - Parameter text: The line to show.
    public init(_ text: String) {
        self.text = text
    }

    public var body: some View {
        Text(text)
            .font(SottoFont.body(size: 13))
            .foregroundStyle(SottoColor.slate)
            .frame(maxWidth: .infinity, maxHeight: .infinity)
            .background(SottoColor.surface0)
    }
}

#Preview {
    WorkspacePrompt("Select a service.").frame(width: 400, height: 300)
}
