// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

import Foundation
@testable import SottoDesign
import SwiftUI
import Testing

/// WCAG 2.x contrast ratio of two opaque colors, from 1 to 21.
private func contrast(_ first: Color, _ second: Color) -> Double {
    let lighter = max(luminance(first), luminance(second))
    let darker = min(luminance(first), luminance(second))
    return (lighter + 0.05) / (darker + 0.05)
}

private func luminance(_ color: Color) -> Double {
    let resolved = color.resolve(in: EnvironmentValues())
    return 0.2126 * Double(resolved.linearRed)
        + 0.7152 * Double(resolved.linearGreen)
        + 0.0722 * Double(resolved.linearBlue)
}

@Suite("Text contrast")
struct ContrastTests {
    private static let surfaces = [SottoColor.surface0, SottoColor.surface1, SottoColor.surface2, SottoColor.surface3]

    @Test("the calculator agrees with known ratios")
    func calculator() {
        #expect(abs(contrast(.white, .black) - 21) < 0.01)
        #expect(abs(contrast(SottoColor.slateDim, SottoColor.surface0) - 1.5) < 0.01)
    }

    @Test(
        "every text token reads at 4.5:1 on every surface",
        arguments: [SottoColor.mint, SottoColor.slate, SottoColor.amber, SottoColor.teal, SottoColor.peach]
    )
    func textTokens(token: Color) {
        for surface in Self.surfaces {
            #expect(contrast(token, surface) >= 4.5)
        }
    }
}

/// `slateDim` is 1.5:1 on the canvas: a line color, never a text or status color.
@Suite("slateDim stays on lines")
struct SlateDimUsageTests {
    /// The one decorative symbol that keeps it, by file. It carries no information and
    /// is hidden from accessibility.
    private static let decorative = "SectionPlaceholder.swift"

    private static let lineShapes = [
        "Divider().overlay(SottoColor.slateDim",
        "Rectangle().fill(SottoColor.slateDim",
        ".stroke(",
        "static let slateDim",
    ]

    @Test("no source uses slateDim for anything but a line")
    func sources() throws {
        let root = URL(fileURLWithPath: #filePath)
            .deletingLastPathComponent()
            .deletingLastPathComponent()
            .deletingLastPathComponent()
            .appendingPathComponent("Sources")
        let files = try #require(FileManager.default.enumerator(at: root, includingPropertiesForKeys: nil))
        var uses = 0
        var decorativeUses = 0
        var offenders: [String] = []
        for case let file as URL in files where file.pathExtension == "swift" {
            let lines = try String(contentsOf: file, encoding: .utf8).components(separatedBy: "\n")
            for (index, line) in lines.enumerated() {
                let code = line.trimmingCharacters(in: .whitespaces)
                guard code.contains("slateDim"), !code.hasPrefix("//") else {
                    continue
                }
                uses += 1
                if file.lastPathComponent == Self.decorative, code == ".foregroundStyle(SottoColor.slateDim)" {
                    decorativeUses += 1
                } else if code.contains("foreground") || !Self.lineShapes.contains(where: code.contains) {
                    offenders.append("\(file.lastPathComponent):\(index + 1): \(code)")
                }
            }
        }
        #expect(uses > 0, "the scan found nothing, so it is not reading the sources")
        #expect(decorativeUses <= 1)
        #expect(offenders.isEmpty, "use SottoColor.slate:\n\(offenders.joined(separator: "\n"))")
    }
}
