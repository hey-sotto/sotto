// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import CoreText
@testable import SottoDesign
import Testing

// Serialized: both tests register the same process-wide Core Text font state, so
// running them in parallel races CTFontManagerCopyAvailableFontFamilyNames' cache.
@Suite("Bundled fonts", .serialized)
struct SottoFontTests {
    @Test("registration makes both families resolvable")
    func familiesRegister() {
        SottoFont.registerBundledFonts()
        let families = Set(CTFontManagerCopyAvailableFontFamilyNames() as? [String] ?? [])
        #expect(families.contains("Fraunces"))
        #expect(families.contains("Hanken Grotesk"))
    }

    @Test("registration is idempotent")
    func registerTwice() {
        SottoFont.registerBundledFonts()
        SottoFont.registerBundledFonts()
        let families = Set(CTFontManagerCopyAvailableFontFamilyNames() as? [String] ?? [])
        #expect(families.contains("Fraunces"))
    }
}
