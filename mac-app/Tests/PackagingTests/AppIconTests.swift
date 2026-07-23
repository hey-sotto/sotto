// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import CoreGraphics
import Foundation
import ImageIO
@testable import Packaging
import XCTest

/// Covers the generated app icon: its geometry, its palette, the rendered PNG, and the
/// `.iconset` layout `iconutil` turns into `Sotto.icns`.
final class AppIconTests: XCTestCase {
    private let artwork = AppIconArtwork.standard

    // MARK: - Geometry

    func testTheMarkIsFiveBarsCenteredInTheCanvas() {
        let side: CGFloat = 1024
        let bars = artwork.barRects(canvasSide: side)
        XCTAssertEqual(bars.count, 5)
        // Centered both ways, so the mark reads the same in the Dock and in Finder. The
        // tolerance is one pixel because the bars snap to the pixel grid.
        for bar in bars {
            XCTAssertEqual(bar.midY, side / 2, accuracy: 1)
        }
        XCTAssertEqual(bars[0].minX + bars[4].maxX, side, accuracy: 1)
        XCTAssertEqual(bars[1].minX + bars[3].maxX, side, accuracy: 1)
        XCTAssertEqual(bars[2].midX, side / 2, accuracy: 1)
    }

    func testBarsSnapToWholePixelsAtEverySlot() {
        // A bar that straddles a pixel boundary blends with the canvas instead of reading
        // as amber, which is what ruins the 16pt slot. Snapping keeps every edge crisp.
        for slot in AppIconSet.slots {
            let side = CGFloat(slot.pixelSide)
            for bar in artwork.barRects(canvasSide: side) {
                XCTAssertEqual(bar.minX, bar.minX.rounded(), accuracy: 0.001, "\(slot.fileName)")
                XCTAssertEqual(bar.minY, bar.minY.rounded(), accuracy: 0.001, "\(slot.fileName)")
                XCTAssertEqual(bar.width, bar.width.rounded(), accuracy: 0.001, "\(slot.fileName)")
                XCTAssertEqual(bar.height, bar.height.rounded(), accuracy: 0.001, "\(slot.fileName)")
                XCTAssertGreaterThanOrEqual(bar.width, 1, "\(slot.fileName)")
                XCTAssertGreaterThanOrEqual(bar.height, bar.width, "\(slot.fileName)")
            }
        }
    }

    func testBarHeightsRiseToTheCenterAndMirror() {
        let bars = artwork.barRects(canvasSide: 1024)
        XCTAssertLessThan(bars[0].height, bars[1].height)
        XCTAssertLessThan(bars[1].height, bars[2].height)
        XCTAssertEqual(bars[0].height, bars[4].height, accuracy: 0.001)
        XCTAssertEqual(bars[1].height, bars[3].height, accuracy: 0.001)
    }

    func testBarsAreSeparatedAndFitInsideTheRoundedSquare() {
        for slot in AppIconSet.slots {
            let side = CGFloat(slot.pixelSide)
            let square = artwork.squareRect(canvasSide: side)
            let bars = artwork.barRects(canvasSide: side)
            for bar in bars {
                XCTAssertTrue(square.contains(bar), "\(bar) escapes \(square) at \(slot.fileName)")
            }
            for (left, right) in zip(bars, bars.dropFirst()) {
                XCTAssertLessThan(left.maxX, right.minX, "bars must not touch at \(slot.fileName)")
            }
        }
    }

    func testTheRoundedSquareIsInsetInsideTheCanvas() {
        let side: CGFloat = 1024
        let square = artwork.squareRect(canvasSide: side)
        // macOS icons leave a margin around the rounded square so they align on the
        // Big Sur grid rather than filling the tile edge to edge.
        XCTAssertGreaterThan(square.minX, 0)
        XCTAssertEqual(square.width, square.height, accuracy: 0.001)
        XCTAssertEqual(square.midX, side / 2, accuracy: 0.001)
        XCTAssertEqual(square.midY, side / 2, accuracy: 0.001)
        XCTAssertLessThan(artwork.cornerRadius(canvasSide: side), square.width / 2)
        XCTAssertGreaterThan(artwork.cornerRadius(canvasSide: side), 0)
    }

    func testGeometryScalesWithTheCanvas() {
        // One artwork definition serves every slot from 16pt to 1024px, so the small
        // sizes are the same drawing rather than a separate hand-tuned mark. Halving the
        // canvas halves the mark, up to the pixel snapping.
        let large = artwork.barRects(canvasSide: 1024)
        let small = artwork.barRects(canvasSide: 512)
        for (big, little) in zip(large, small) {
            XCTAssertEqual(big.minX / 2, little.minX, accuracy: 1)
            XCTAssertEqual(big.height / 2, little.height, accuracy: 1)
        }
    }

    // MARK: - Palette

    func testPaletteMatchesTheSottoTokens() {
        // Amber on near-black, the identity in CLAUDE.md and SottoDesign's SottoColor.
        // These literals are the same values SottoColor and the phone's Color.kt use.
        XCTAssertEqual(AppIconPalette.canvasBottom, 0x0B0D10)
        XCTAssertEqual(AppIconPalette.canvasTop, 0x1D2531)
        XCTAssertEqual(AppIconPalette.markBottom, 0xFFB454)
        XCTAssertEqual(AppIconPalette.markTop, 0xFFD9A0)
    }

    // MARK: - Rendering

    func testRenderedIconIsASquarePNGOfTheRequestedSize() throws {
        let data = try AppIconRenderer.pngData(pixelSide: 128)
        XCTAssertEqual(Array(data.prefix(8)), [0x89, 0x50, 0x4E, 0x47, 0x0D, 0x0A, 0x1A, 0x0A])
        let image = try decode(data)
        XCTAssertEqual(image.width, 128)
        XCTAssertEqual(image.height, 128)
    }

    func testRenderingRejectsANonPositiveSize() {
        XCTAssertThrowsError(try AppIconRenderer.pngData(pixelSide: 0)) { error in
            XCTAssertEqual(error as? AppIconRenderError, .invalidSize(0))
        }
    }

    func testTheTileCornerIsTransparentAndTheCanvasCarriesThePalette() throws {
        let side = 256
        let pixels = try render(pixelSide: side)
        // Outside the rounded square: fully transparent, so the icon reads as a tile
        // rather than a black square.
        XCTAssertEqual(pixels[2, 2].alpha, 0)
        // The canvas gradient runs the length of the tile, so sampling just inside each
        // edge pins the rendered color to the palette literal rather than to a band. A
        // colorspace mismatch anywhere in the pipeline shifts these by 8 or more.
        let square = artwork.squareRect(canvasSide: CGFloat(side))
        assertMatches(pixels[side / 2, Int(square.minY) + 2], AppIconPalette.canvasTop)
        assertMatches(pixels[side / 2, Int(square.maxY) - 2], AppIconPalette.canvasBottom)
    }

    func testTheMarkRendersInTheBrandAmber() throws {
        let side = 256
        let pixels = try render(pixelSide: side)
        let center = artwork.barRects(canvasSide: CGFloat(side))[2]
        let column = Int(center.midX)
        assertMatches(pixels[column, Int(center.minY) + 2], AppIconPalette.markTop)
        assertMatches(pixels[column, Int(center.maxY) - 2], AppIconPalette.markBottom)
    }

    func testTheMarkStaysSaturatedAtTheSmallestSlot() throws {
        // The 16pt Finder slot is where a subpixel bar turns to mud: a half-covered
        // amber bar blends with the near-black canvas and the focal center bar reads
        // darker than the short outer ones.
        let side = 16
        let pixels = try render(pixelSide: side)
        let bars = artwork.barRects(canvasSide: CGFloat(side))
        for bar in bars {
            let sample = pixels[Int(bar.midX), Int(bar.midY)]
            XCTAssertEqual(sample.alpha, 255)
            XCTAssertGreaterThan(sample.red, 240, "bar at \(bar) is washed out")
            XCTAssertGreaterThan(sample.green, 170, "bar at \(bar) is washed out")
        }
        // The center bar is the focal point, so it must not be the dimmest one.
        let center = pixels[Int(bars[2].midX), Int(bars[2].midY)]
        let outer = pixels[Int(bars[0].midX), Int(bars[0].midY)]
        XCTAssertGreaterThanOrEqual(Int(center.red), Int(outer.red) - 4)
    }

    /// Asserts a rendered pixel is the palette color, within a tolerance that allows for
    /// the two rows of gradient between the sample and the exact endpoint.
    private func assertMatches(
        _ pixel: Pixel,
        _ hex: UInt32,
        file: StaticString = #filePath,
        line: UInt = #line
    ) {
        let expected = (
            red: Int((hex >> 16) & 0xFF),
            green: Int((hex >> 8) & 0xFF),
            blue: Int(hex & 0xFF)
        )
        XCTAssertEqual(pixel.alpha, 255, file: file, line: line)
        XCTAssertEqual(Int(pixel.red), expected.red, accuracy: 3, file: file, line: line)
        XCTAssertEqual(Int(pixel.green), expected.green, accuracy: 3, file: file, line: line)
        XCTAssertEqual(Int(pixel.blue), expected.blue, accuracy: 3, file: file, line: line)
    }

    // MARK: - Icon set

    func testIconSetCoversEveryMacOSSlot() {
        let names = AppIconSet.slots.map(\.fileName)
        XCTAssertEqual(names, [
            "icon_16x16.png", "icon_16x16@2x.png",
            "icon_32x32.png", "icon_32x32@2x.png",
            "icon_128x128.png", "icon_128x128@2x.png",
            "icon_256x256.png", "icon_256x256@2x.png",
            "icon_512x512.png", "icon_512x512@2x.png",
        ])
        XCTAssertEqual(AppIconSet.slots.map(\.pixelSide), [16, 32, 32, 64, 128, 256, 256, 512, 512, 1024])
    }

    func testWritingTheIconSetProducesEveryPNGAtItsPixelSize() throws {
        let directory = try temporaryDirectory().appendingPathComponent(SottoIdentity.iconSetName)
        try AppIconSet.write(to: directory)

        let written = try FileManager.default.contentsOfDirectory(atPath: directory.path).sorted()
        XCTAssertEqual(written, AppIconSet.slots.map(\.fileName).sorted())
        for slot in AppIconSet.slots {
            let data = try Data(contentsOf: directory.appendingPathComponent(slot.fileName))
            let image = try decode(data)
            XCTAssertEqual(image.width, slot.pixelSide, "\(slot.fileName)")
            XCTAssertEqual(image.height, slot.pixelSide, "\(slot.fileName)")
        }
    }

    func testWritingTheIconSetIsRepeatable() throws {
        // package.sh may re-run into a dirty dist/, so a second write must not fail.
        let directory = try temporaryDirectory().appendingPathComponent(SottoIdentity.iconSetName)
        try AppIconSet.write(to: directory)
        try AppIconSet.write(to: directory)
        let written = try FileManager.default.contentsOfDirectory(atPath: directory.path)
        XCTAssertEqual(written.count, AppIconSet.slots.count)
    }

    func testIconUtilConvertsTheGeneratedIconSet() throws {
        let iconutil = URL(fileURLWithPath: "/usr/bin/iconutil")
        guard FileManager.default.isExecutableFile(atPath: iconutil.path) else {
            throw XCTSkip("iconutil is unavailable on this machine")
        }
        let root = try temporaryDirectory()
        let iconset = root.appendingPathComponent(SottoIdentity.iconSetName)
        let icns = root.appendingPathComponent(SottoIdentity.iconFileName)
        try AppIconSet.write(to: iconset)

        // The real contract: Apple's tool accepts the slot names and sizes verbatim.
        let process = Process()
        process.executableURL = iconutil
        process.arguments = ["--convert", "icns", iconset.path, "--output", icns.path]
        try process.run()
        process.waitUntilExit()

        XCTAssertEqual(process.terminationStatus, 0)
        XCTAssertTrue(FileManager.default.fileExists(atPath: icns.path))
        let icnsData = try Data(contentsOf: icns)
        XCTAssertEqual(String(bytes: icnsData.prefix(4), encoding: .utf8), "icns")
    }

    // MARK: - Helpers

    private func temporaryDirectory() throws -> URL {
        let directory = URL(fileURLWithPath: NSTemporaryDirectory())
            .appendingPathComponent("sotto-icon-tests-\(UUID().uuidString)")
        try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
        addTeardownBlock { try? FileManager.default.removeItem(at: directory) }
        return directory
    }

    private func decode(_ data: Data) throws -> CGImage {
        let source = try XCTUnwrap(CGImageSourceCreateWithData(data as CFData, nil))
        return try XCTUnwrap(CGImageSourceCreateImageAtIndex(source, 0, nil))
    }

    /// One RGBA8 sample from a rendered icon.
    private struct Pixel {
        let red: UInt8
        let green: UInt8
        let blue: UInt8
        let alpha: UInt8
    }

    /// An RGBA8 pixel readback of a rendered icon, addressed by top-left coordinates.
    private struct PixelGrid {
        let side: Int
        let bytes: [UInt8]

        subscript(_ column: Int, _ row: Int) -> Pixel {
            let offset = (row * side + column) * 4
            return Pixel(
                red: bytes[offset],
                green: bytes[offset + 1],
                blue: bytes[offset + 2],
                alpha: bytes[offset + 3]
            )
        }
    }

    private func render(pixelSide: Int) throws -> PixelGrid {
        let image = try decode(AppIconRenderer.pngData(pixelSide: pixelSide))
        let rowBytes = pixelSide * 4
        let context = try XCTUnwrap(CGContext(
            data: nil,
            width: pixelSide,
            height: pixelSide,
            bitsPerComponent: 8,
            bytesPerRow: rowBytes,
            space: CGColorSpaceCreateDeviceRGB(),
            bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue
        ))
        context.draw(image, in: CGRect(x: 0, y: 0, width: pixelSide, height: pixelSide))
        let base = try XCTUnwrap(context.data).assumingMemoryBound(to: UInt8.self)
        // A bitmap context stores row 0 at the top of the image (the reason drawing into
        // one is described as flipped), so memory order already reads top-left down.
        let raw = UnsafeBufferPointer(start: base, count: pixelSide * rowBytes)
        return PixelGrid(side: pixelSide, bytes: Array(raw))
    }
}
