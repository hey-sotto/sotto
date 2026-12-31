// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

import SwiftUI

public extension Color {
    /// Builds an opaque sRGB color from a 0xRRGGBB integer.
    ///
    /// The sotto palette is shared with the Android app, which specifies colors as hex.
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

/// The sotto color tokens, shared with the phone's `Color.kt` so the Mac and the phone
/// render one identity: a warm amber primary on a near-black canvas.
public enum SottoColor {
    /// The canvas: panel and window background (Ink0, near-black).
    public static let surface0 = Color(hex: 0x0B0D10)
    /// A raised row or card (Ink1).
    public static let surface1 = Color(hex: 0x11151B)
    /// A hovered row (Ink2). A selected row is `selectionFill`.
    public static let surface2 = Color(hex: 0x161C25)
    /// An accent container (Ink3).
    public static let surface3 = Color(hex: 0x1D2531)

    /// The brand primary: selection, primary actions, the wordmark accent.
    public static let amber = Color(hex: 0xFFB454)
    /// A lighter amber tint for on-primary accents.
    public static let amberTint = Color(hex: 0xFFD9A0)
    /// Secondary "connected / safe": a healthy fleet and a running service.
    public static let teal = Color(hex: 0x5FD3C4)
    /// The shimmer highlight (a brighter teal).
    public static let tealBright = Color(hex: 0x7FE3D6)
    /// Error / sensitive states: a failed service, or the reject action.
    public static let peach = Color(hex: 0xFF8C6B)

    /// Primary text (warm off-white).
    public static let mint = Color(hex: 0xE9E5D9)
    /// Muted secondary text.
    public static let slate = Color(hex: 0x97A0AB)
    /// Hairlines and outlines only: 1.5:1 on the canvas, so never text or a status dot (use `slate`).
    public static let slateDim = Color(hex: 0x2A323D)

    /// The label on a coral filled button, applied with `sottoOnPeachLabel()`.
    public static let onPeach = surface0

    /// The fill behind a selected list or sidebar row. Faint enough that `slate` still reads at
    /// 4.5:1 on it, so the row also needs a heavier title.
    public static let selectionFill = amber.opacity(0.2)
    /// The fill behind a badge, a light wash of the badge's own text color.
    public static func badgeFill(_ color: Color) -> Color {
        color.opacity(0.16)
    }
}

public extension View {
    /// Colors the label of a coral filled button. macOS draws it white, 2.3:1, and ignores a
    /// style set on the button itself, so this goes on the label.
    func sottoOnPeachLabel() -> some View {
        modifier(OnPeachLabel())
    }
}

/// Dark on the bright fill. A disabled fill is dim, so the light text reads there instead.
private struct OnPeachLabel: ViewModifier {
    @Environment(\.isEnabled) private var isEnabled

    func body(content: Content) -> some View {
        content.foregroundStyle(isEnabled ? SottoColor.onPeach : SottoColor.mint)
    }
}
