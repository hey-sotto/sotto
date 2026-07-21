// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

/// Pure formatting for the short authentication string (SAS) shown during pairing.
///
/// Kept separate from the view so the security-relevant grouping and the digit-by-digit
/// VoiceOver reading can be unit-tested in isolation.
enum SASFormat {
    /// Groups a six-character SAS as "XXX XXX" for legibility. Any other length is
    /// returned unchanged so an unexpected value is never silently mangled.
    ///
    /// - Parameter sas: The raw SAS (whitespace is ignored).
    /// - Returns: The grouped string, or the input if it is not six characters.
    static func grouped(_ sas: String) -> String {
        let digits = sas.filter { !$0.isWhitespace }
        guard digits.count == 6 else {
            return sas
        }
        let mid = digits.index(digits.startIndex, offsetBy: 3)
        return "\(digits[..<mid]) \(digits[mid...])"
    }

    /// Reads a SAS one character at a time so VoiceOver never speaks it as a number
    /// (so "472916" is heard as "4 7 2 9 1 6", not "four hundred seventy-two thousand...").
    ///
    /// - Parameter sas: The raw SAS (whitespace is ignored).
    /// - Returns: The characters joined by spaces.
    static func spelledOut(_ sas: String) -> String {
        sas.filter { !$0.isWhitespace }.map(String.init).joined(separator: " ")
    }
}
