// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

@testable import SottoDesign
import SwiftUI
import Testing

@Suite("SottoColor tokens")
struct SottoColorTests {
    @Test("hex initializer maps bytes to sRGB components")
    func hexComponents() {
        let color = Color(hex: 0x5FD3C4)
        let resolved = color.resolve(in: EnvironmentValues())
        #expect(abs(resolved.red - 95.0 / 255.0) < 0.001)
        #expect(abs(resolved.green - 211.0 / 255.0) < 0.001)
        #expect(abs(resolved.blue - 196.0 / 255.0) < 0.001)
    }

    @Test("teal token is the phone's primary")
    func tealMatchesPhone() {
        let resolved = SottoColor.teal.resolve(in: EnvironmentValues())
        let expected = Color(hex: 0x5FD3C4).resolve(in: EnvironmentValues())
        #expect(resolved == expected)
    }
}
