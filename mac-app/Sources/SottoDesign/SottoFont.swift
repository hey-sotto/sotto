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

    /// The `SOTTO` wordmark font (Fraunces Black, the heavy display logotype).
    public static func wordmark(size: CGFloat = 15) -> Font {
        scaled(serif, size: size).weight(.black)
    }

    /// A Fraunces heading (window titles, the aggregate status line).
    public static func heading(size: CGFloat) -> Font {
        scaled(serif, size: size).weight(.semibold)
    }

    /// Hanken Grotesk body text.
    public static func body(size: CGFloat = 13, weight: Font.Weight = .regular) -> Font {
        scaled(sans, size: size).weight(weight)
    }

    /// The Dynamic Type ramp a point size belongs on.
    ///
    /// `Font.custom(_:size:)` scales every custom font relative to `.body`, so at a large text
    /// setting a 22pt pane heading and a 10pt column label grow by the same multiplier and the
    /// hierarchy the sizes were chosen to express flattens out. Naming the nearest system text
    /// style instead puts each size on the ramp AppKit would have used for it.
    ///
    /// - Parameter size: The design's point size.
    /// - Returns: The text style to scale relative to.
    public static func textStyle(forSize size: CGFloat) -> Font.TextStyle {
        switch size {
        case 24...: .largeTitle
        case 19 ..< 24: .title
        case 16 ..< 19: .title2
        case 15 ..< 16: .title3
        case 13 ..< 15: .body
        case 12 ..< 13: .callout
        case 11 ..< 12: .subheadline
        default: .caption
        }
    }

    /// A bundled family at a point size, scaling on that size's own Dynamic Type ramp.
    private static func scaled(_ family: String, size: CGFloat) -> Font {
        .custom(family, size: size, relativeTo: textStyle(forSize: size))
    }
}
