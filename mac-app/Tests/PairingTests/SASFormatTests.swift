// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

@testable import Pairing
import Testing

@Suite("SAS formatting")
struct SASFormatTests {
    @Test("groups a six-digit SAS as 3 plus 3")
    func groupsSix() {
        #expect(SASFormat.grouped("472916") == "472 916")
    }

    @Test("returns non-six-length input unchanged")
    func passesThroughOtherLengths() {
        #expect(SASFormat.grouped("12345") == "12345")
        #expect(SASFormat.grouped("1234567") == "1234567")
    }

    @Test("spells out each character separated by spaces")
    func spellsOut() {
        #expect(SASFormat.spelledOut("472916") == "4 7 2 9 1 6")
    }
}
