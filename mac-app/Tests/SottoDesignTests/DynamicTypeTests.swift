// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

@testable import SottoDesign
import SwiftUI
import Testing

/// Which Dynamic Type ramp each of the app's point sizes rides.
///
/// `Font.custom(_:size:)` scales everything relative to `.body`, so a 44pt pairing code and a
/// 10pt column heading grow by the same multiplier and the type hierarchy flattens as the user
/// turns text up. Pinning the size-to-style mapping is what keeps a heading scaling like a
/// heading and a caption like a caption.
@Suite("Dynamic Type ramps")
struct DynamicTypeTests {
    @Test("display sizes ride the large-title ramp")
    func displaySizes() {
        #expect(SottoFont.textStyle(forSize: 44) == .largeTitle)
        #expect(SottoFont.textStyle(forSize: 24) == .largeTitle)
    }

    @Test("window and pane headings ride the title ramps")
    func headingSizes() {
        #expect(SottoFont.textStyle(forSize: 22) == .title)
        #expect(SottoFont.textStyle(forSize: 20) == .title)
        #expect(SottoFont.textStyle(forSize: 16) == .title2)
        #expect(SottoFont.textStyle(forSize: 15) == .title3)
    }

    @Test("body copy rides the body ramp")
    func bodySizes() {
        #expect(SottoFont.textStyle(forSize: 13) == .body)
        #expect(SottoFont.textStyle(forSize: 14) == .body)
    }

    @Test("captions and column headings ride the small ramps")
    func captionSizes() {
        #expect(SottoFont.textStyle(forSize: 12) == .callout)
        #expect(SottoFont.textStyle(forSize: 11) == .subheadline)
        #expect(SottoFont.textStyle(forSize: 10) == .caption)
        #expect(SottoFont.textStyle(forSize: 9) == .caption)
    }

    @Test("the ramp never goes backwards as the size grows")
    func rampIsMonotonic() {
        // A larger point size must never land on a smaller ramp; that would make one heading
        // grow slower than the caption beneath it at large text sizes.
        let ordered: [Font.TextStyle] = [.caption, .subheadline, .callout, .body, .title3, .title2, .title, .largeTitle]
        var lowest = 0
        for size in stride(from: 8.0, through: 48.0, by: 1.0) {
            guard let rank = ordered.firstIndex(of: SottoFont.textStyle(forSize: size)) else {
                Issue.record("size \(size) mapped outside the ramp")
                return
            }
            #expect(rank >= lowest)
            lowest = rank
        }
    }
}
