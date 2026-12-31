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

/// A translucent fill as it lands on an opaque background, blended in sRGB as the screen does.
private func composite(_ fill: Color, over background: Color) -> Color {
    let top = fill.resolve(in: EnvironmentValues())
    let bottom = background.resolve(in: EnvironmentValues())
    let alpha = Double(top.opacity)
    func blend(_ upper: Float, _ lower: Float) -> Double {
        alpha * Double(upper) + (1 - alpha) * Double(lower)
    }
    return Color(
        .sRGB,
        red: blend(top.red, bottom.red),
        green: blend(top.green, bottom.green),
        blue: blend(top.blue, bottom.blue)
    )
}

private func luminance(_ color: Color) -> Double {
    let resolved = color.resolve(in: EnvironmentValues())
    return 0.2126 * Double(resolved.linearRed)
        + 0.7152 * Double(resolved.linearGreen)
        + 0.0722 * Double(resolved.linearBlue)
}

@Suite("Text contrast")
struct ContrastTests {
    static let textColors = [
        SottoColor.mint, SottoColor.slate, SottoColor.amber,
        SottoColor.amberTint, SottoColor.teal, SottoColor.peach,
    ]

    private static let surfaces = [SottoColor.surface0, SottoColor.surface1, SottoColor.surface2, SottoColor.surface3]

    @Test("the calculator agrees with known ratios")
    func calculator() {
        #expect(abs(contrast(.white, .black) - 21) < 0.01)
        #expect(abs(contrast(SottoColor.slateDim, SottoColor.surface0) - 1.5) < 0.01)
    }

    @Test(
        "every text token reads at 4.5:1 on every surface",
        arguments: ContrastTests.textColors
    )
    func textTokens(token: Color) {
        for surface in Self.surfaces {
            #expect(contrast(token, surface) >= 4.5)
        }
    }

    /// Every selected row sits on `surface0`. `surface1` is margin for a list moved onto a card.
    private static let selectedRowSurfaces = [SottoColor.surface0, SottoColor.surface1]

    @Test(
        "every text token reads at 4.5:1 on a selected row",
        arguments: ContrastTests.textColors
    )
    func selectedRows(token: Color) {
        for surface in Self.selectedRowSurfaces {
            #expect(contrast(token, composite(SottoColor.selectionFill, over: surface)) >= 4.5)
        }
    }

    @Test("the model badges read at 4.5:1 on a selected row", arguments: [SottoColor.teal, SottoColor.amber])
    func selectedRowBadges(color: Color) {
        for surface in Self.selectedRowSurfaces {
            let row = composite(SottoColor.selectionFill, over: surface)
            #expect(contrast(color, composite(SottoColor.badgeFill(color), over: row)) >= 4.5)
        }
    }

    @Test("the label on a coral button reads at 4.5:1")
    func coralButtonLabel() {
        #expect(contrast(SottoColor.onPeach, SottoColor.peach) >= 4.5)
    }

    /// macOS draws a white label on a coral fill (2.3:1), and only the label itself can override it.
    @Test("every coral button sets its label color")
    func coralButtons() throws {
        var buttons = 0
        for file in try swiftSources() {
            let source = try String(contentsOf: file, encoding: .utf8)
            let coral = source.components(separatedBy: ".tint(SottoColor.peach)").count - 1
            let labelled = source.components(separatedBy: ".sottoOnPeachLabel()").count - 1
            buttons += coral
            #expect(labelled == coral, "\(file.lastPathComponent)")
        }
        #expect(buttons > 0, "the scan found no coral button, so it is not testing anything")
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
        "static let slateDim",
    ]

    /// The outlines, one per file: the chat tag capsule, the reply bubble and the composer field.
    /// Listed by file so that a stroked status dot elsewhere does not pass as a line.
    private static let outlined: Set = ["ChatListRow.swift", "ChatTranscriptView.swift", "ChatComposer.swift"]

    @Test("no source uses slateDim for anything but a line")
    func sources() throws {
        var uses = 0
        var decorativeUses = 0
        var offenders: [String] = []
        var strokes: [String: Int] = [:]
        for file in try swiftSources() {
            let lines = try String(contentsOf: file, encoding: .utf8).components(separatedBy: "\n")
            for (index, line) in lines.enumerated() {
                let code = line.trimmingCharacters(in: .whitespaces)
                guard code.contains("slateDim"), !code.hasPrefix("//") else {
                    continue
                }
                uses += 1
                let name = file.lastPathComponent
                let next = index + 1 < lines.count ? lines[index + 1].trimmingCharacters(in: .whitespaces) : ""
                let decorated = code == ".foregroundStyle(SottoColor.slateDim)" && next == ".accessibilityHidden(true)"
                if name == Self.decorative, decorated {
                    decorativeUses += 1
                    continue
                }
                var isLine = Self.lineShapes.contains(where: code.contains)
                if code.contains(".stroke("), Self.outlined.contains(name) {
                    strokes[name, default: 0] += 1
                    isLine = strokes[name] == 1
                }
                if code.contains("foreground") || !isLine {
                    offenders.append("\(name):\(index + 1): \(code)")
                }
            }
        }
        #expect(uses > 0, "the scan found nothing, so it is not reading the sources")
        #expect(decorativeUses <= 1)
        let advice = "use SottoColor.slate, or add a real outline to `outlined` (one stroke a file)"
        #expect(offenders.isEmpty, "\(advice):\n\(offenders.joined(separator: "\n"))")
    }
}

/// A selected row is one fill token, and the fill is never the only cue.
@Suite("Selected rows")
struct SelectedRowTests {
    @Test(
        "every list and the sidebar fill the selected row with the token",
        arguments: [
            "ChatsPane", "DevicesPane", "MemoriesPane", "ModelsPane",
            "ProjectsPane", "WorkspaceSidebar", "WorkspaceWindow",
        ]
    )
    func oneToken(view: String) throws {
        let file = try #require(try swiftSources().first { $0.lastPathComponent == "\(view).swift" })
        let source = try String(contentsOf: file, encoding: .utf8)
        #expect(source.contains("isSelected ? SottoColor.selectionFill"))
    }

    @Test(
        "the selected title is heavier in every list and in the sidebar",
        arguments: [
            "ChatListRow", "DeviceListRow", "MemoryListRow", "ModelListRow",
            "ProjectListRow", "ServiceListRow", "WorkspaceSidebar",
        ]
    )
    func heavierTitle(view: String) throws {
        let file = try #require(try swiftSources().first { $0.lastPathComponent == "\(view).swift" })
        let source = try String(contentsOf: file, encoding: .utf8)
        #expect(source.contains("weight: isSelected ? .semibold : .regular"))
    }
}

/// Every Swift file under `mac-app/Sources`.
private func swiftSources() throws -> [URL] {
    let root = URL(fileURLWithPath: #filePath)
        .deletingLastPathComponent()
        .deletingLastPathComponent()
        .deletingLastPathComponent()
        .appendingPathComponent("Sources")
    let files = try #require(FileManager.default.enumerator(at: root, includingPropertiesForKeys: nil))
    return files.compactMap { $0 as? URL }.filter { $0.pathExtension == "swift" }
}
