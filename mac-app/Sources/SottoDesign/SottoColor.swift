// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import SwiftUI

public extension Color {
    /// Builds an opaque sRGB color from a 0xRRGGBB integer.
    ///
    /// The SOTTO palette is shared with the Android app, which specifies colors as hex.
    /// Using the same literal here keeps the two products byte-for-byte identical.
    ///
    /// - Parameter hex: A 24-bit `0xRRGGBB` value.
    init(hex: UInt32) {
        let red = Double((hex >> 16) & 0xFF) / 255.0
        let green = Double((hex >> 8) & 0xFF) / 255.0
        let blue = Double(hex & 0xFF) / 255.0
        self.init(.sRGB, red: red, green: green, blue: blue, opacity: 1.0)
    }
}

/// The SOTTO color tokens, ported from the phone's `Color.kt` so the Mac and the phone
/// render one identity. Deep-teal canvas, bright teal primary, warm amber and peach.
public enum SottoColor {
    /// The canvas: panel and window background.
    public static let surface0 = Color(hex: 0x04181A)
    /// A raised row or card.
    public static let surface1 = Color(hex: 0x0A2426)
    /// A hovered or selected row.
    public static let surface2 = Color(hex: 0x123234)
    /// An accent container.
    public static let surface3 = Color(hex: 0x17383A)

    /// Primary: healthy fleet, running service.
    public static let teal = Color(hex: 0x5FD3C4)
    /// The shimmer highlight (a brighter teal).
    public static let tealBright = Color(hex: 0x7FE3D6)
    /// Warning: a service starting, or a degraded fleet.
    public static let amber = Color(hex: 0xFFB454)
    /// Error: a failed service, or the reject action.
    public static let peach = Color(hex: 0xFF8C6B)

    /// Primary text.
    public static let mint = Color(hex: 0xDFFAF5)
    /// Muted secondary text.
    public static let slate = Color(hex: 0x97A0AB)
    /// Hairlines and the flat (stopped) meter.
    public static let slateDim = Color(hex: 0x3A5254)
}
