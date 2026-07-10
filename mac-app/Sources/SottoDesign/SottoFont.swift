// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import CoreText
import SwiftUI

/// The SOTTO type system: the phone's Fraunces + Hanken Grotesk pairing on the Mac.
///
/// Fraunces (a display serif) carries the wordmark, window headings, and the one
/// aggregate status line; Hanken Grotesk carries everything else. The two variable TTFs
/// are bundled in this target's resources and registered once at launch, so the app
/// needs no user font install.
public enum SottoFont {
    /// The Fraunces family name as registered.
    public static let serif = "Fraunces"
    /// The Hanken Grotesk family name as registered.
    public static let sans = "Hanken Grotesk"

    private static var didRegister = false

    /// Registers the bundled fonts with Core Text. Safe to call more than once.
    public static func registerBundledFonts() {
        guard !didRegister else {
            return
        }
        didRegister = true
        for resource in ["Fraunces", "HankenGrotesk"] {
            guard let url = Bundle.module.url(forResource: resource, withExtension: "ttf") else {
                continue
            }
            CTFontManagerRegisterFontsForURL(url as CFURL, .process, nil)
        }
    }

    /// The `SOTTO` wordmark font (Fraunces SemiBold, used all-caps with tracking).
    public static func wordmark(size: CGFloat = 15) -> Font {
        .custom(serif, size: size).weight(.semibold)
    }

    /// A Fraunces heading (window titles, the aggregate status line).
    public static func heading(size: CGFloat) -> Font {
        .custom(serif, size: size).weight(.semibold)
    }

    /// Hanken Grotesk body text.
    public static func body(size: CGFloat = 13, weight: Font.Weight = .regular) -> Font {
        .custom(sans, size: size).weight(weight)
    }
}
