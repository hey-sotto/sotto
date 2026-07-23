// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import CoreGraphics
import Foundation
import ImageIO
import UniformTypeIdentifiers

/// The colors the app icon is drawn from.
///
/// These are the Sotto tokens as raw `0xRRGGBB` literals: the warm amber mark on the
/// near-black canvas. `SottoDesign.SottoColor` and the phone's `Color.kt` carry the same
/// literals, which is the established way this project keeps one identity across three
/// languages. `Packaging` stays free of SwiftUI (it is linked into a build-time CLI), so
/// the values are repeated here rather than imported, and `AppIconTests` pins them.
public enum AppIconPalette {
    /// The top of the canvas gradient (Ink3, the accent container).
    public static let canvasTop: UInt32 = 0x1D2531
    /// The bottom of the canvas gradient (Ink0, the near-black surface).
    public static let canvasBottom: UInt32 = 0x0B0D10
    /// The top of the mark gradient (the lighter amber tint).
    public static let markTop: UInt32 = 0xFFD9A0
    /// The bottom of the mark gradient (the brand amber).
    public static let markBottom: UInt32 = 0xFFB454
}

/// The geometry of the Sotto app icon: the waveform mark on a rounded square.
///
/// The mark is the same five-bar signature the menu-bar `WaveformGlyph` draws and the
/// Android launcher icon carries, frozen at its rest pose so the icon is a still image
/// of the living glyph. Everything is expressed as a fraction of the canvas side, so one
/// definition renders every slot from 16pt to 1024px without a per-size redraw.
///
/// Coordinates are canvas-local with the origin at the top-left and `y` growing
/// downward; `AppIconRenderer` flips the CoreGraphics context to match.
public struct AppIconArtwork: Sendable, Equatable {
    /// The Sotto icon: five amber bars on a near-black rounded square.
    public static let standard = AppIconArtwork()

    /// The margin on each side of the rounded square, as a fraction of the canvas side.
    /// 100/1024 is the margin of Apple's macOS icon grid, so the tile sits at the same
    /// visual weight as the system apps beside it in the Dock.
    public let insetFraction: CGFloat
    /// The corner radius as a fraction of the rounded square's side (185/824 on the same
    /// grid). The corners are circular, a close stand-in for the continuous-curvature
    /// squircle; macOS does not mask app icons, so the shape has to be drawn here.
    public let cornerFraction: CGFloat
    /// The mark's width as a fraction of the rounded square's side.
    public let markWidthFraction: CGFloat
    /// The mark's height (the tallest bar) as a fraction of the rounded square's side.
    public let markHeightFraction: CGFloat
    /// The gap between two bars, as a multiple of one bar's width.
    public let gapRatio: CGFloat
    /// Each bar's height as a fraction of the mark height, left to right. Symmetric, so
    /// the mark is balanced at any size.
    public let barHeightFractions: [CGFloat]

    /// How many bars the mark has.
    public var barCount: Int {
        barHeightFractions.count
    }

    /// Creates an artwork definition.
    ///
    /// Arguments:
    ///     insetFraction: The margin around the rounded square, per canvas side.
    ///     cornerFraction: The corner radius, per rounded-square side.
    ///     markWidthFraction: The mark's width, per rounded-square side.
    ///     markHeightFraction: The mark's height, per rounded-square side.
    ///     gapRatio: The gap between bars, as a multiple of a bar's width.
    ///     barHeightFractions: Each bar's height, as a fraction of the mark height.
    public init(
        insetFraction: CGFloat = 100.0 / 1024.0,
        cornerFraction: CGFloat = 185.0 / 824.0,
        markWidthFraction: CGFloat = 0.62,
        markHeightFraction: CGFloat = 0.56,
        gapRatio: CGFloat = 0.75,
        barHeightFractions: [CGFloat] = [0.36, 0.68, 1.0, 0.68, 0.36]
    ) {
        self.insetFraction = insetFraction
        self.cornerFraction = cornerFraction
        self.markWidthFraction = markWidthFraction
        self.markHeightFraction = markHeightFraction
        self.gapRatio = gapRatio
        self.barHeightFractions = barHeightFractions
    }

    /// The rounded square that carries the icon, inset inside the canvas.
    ///
    /// Arguments:
    ///     canvasSide: The canvas edge length, in pixels.
    ///
    /// Returns: The centered square the icon is drawn in.
    public func squareRect(canvasSide: CGFloat) -> CGRect {
        let inset = canvasSide * insetFraction
        return CGRect(x: inset, y: inset, width: canvasSide - inset * 2, height: canvasSide - inset * 2)
    }

    /// The corner radius of the rounded square.
    ///
    /// Arguments:
    ///     canvasSide: The canvas edge length, in pixels.
    ///
    /// Returns: The radius, in pixels.
    public func cornerRadius(canvasSide: CGFloat) -> CGFloat {
        squareRect(canvasSide: canvasSide).width * cornerFraction
    }

    /// The bars of the waveform mark, left to right.
    ///
    /// Bars are centered in the rounded square both ways and never touch. Every edge is
    /// snapped to the pixel grid: at the 16pt Finder slot a bar is barely a pixel wide, and
    /// one that straddles a boundary blends halfway into the near-black canvas, which turns
    /// the focal center bar into the dimmest thing in the mark. Snapping costs at most half
    /// a pixel of symmetry and keeps the small slots crisp.
    ///
    /// Arguments:
    ///     canvasSide: The canvas edge length, in pixels.
    ///
    /// Returns: One rect per bar, in pixels.
    public func barRects(canvasSide: CGFloat) -> [CGRect] {
        let square = squareRect(canvasSide: canvasSide)
        let markWidth = square.width * markWidthFraction
        let markHeight = square.height * markHeightFraction
        let count = CGFloat(barCount)
        let barWidth = max(1, (markWidth / (count + (count - 1) * gapRatio)).rounded())
        // At least one whole pixel of canvas between two bars, or they merge into a block.
        let barStride = max(barWidth + 1, (barWidth * (1 + gapRatio)).rounded())
        let snappedWidth = barWidth + barStride * (count - 1)
        let firstX = (square.midX - snappedWidth / 2).rounded()
        return barHeightFractions.enumerated().map { index, fraction in
            let height = max(barWidth, (markHeight * fraction).rounded())
            return CGRect(
                x: firstX + CGFloat(index) * barStride,
                y: (square.midY - height / 2).rounded(),
                width: barWidth,
                height: height
            )
        }
    }

    /// The rounded-rect path of one bar, capsule-ended at any height.
    fileprivate func barPath(_ rect: CGRect) -> CGPath {
        let radius = min(rect.width, rect.height) / 2
        return CGPath(roundedRect: rect, cornerWidth: radius, cornerHeight: radius, transform: nil)
    }
}

/// Why rendering the icon failed.
public enum AppIconRenderError: Error, Equatable {
    /// The requested pixel size was zero or negative.
    case invalidSize(Int)
    /// CoreGraphics refused to create the bitmap context or the image.
    case contextUnavailable
    /// ImageIO could not encode the bitmap as a PNG.
    case encodingFailed
}

/// Renders `AppIconArtwork` to PNG data.
///
/// The icon is generated rather than committed as binary blobs: the artwork is reviewable
/// source, every slot is guaranteed to be the same drawing, and a palette change is a
/// one-line edit instead of ten re-exported files.
public enum AppIconRenderer {
    /// Renders the icon as a square PNG.
    ///
    /// Arguments:
    ///     pixelSide: The edge length of the rendered image, in pixels.
    ///     artwork: The geometry to draw. Defaults to the Sotto icon.
    ///
    /// Returns: The PNG file contents.
    ///
    /// Throws: `AppIconRenderError` if the size is invalid or CoreGraphics/ImageIO fails.
    public static func pngData(pixelSide: Int, artwork: AppIconArtwork = .standard) throws -> Data {
        guard pixelSide > 0 else { throw AppIconRenderError.invalidSize(pixelSide) }
        let image = try render(pixelSide: pixelSide, artwork: artwork)
        return try encodePNG(image)
    }

    /// sRGB end to end: the context, the gradients, and the colors. `CGColor(red:...)`
    /// builds a generic-RGB (gamma 1.8) color, which CoreGraphics would then convert into
    /// a device-RGB bitmap, shifting the shipped amber several steps off the token
    /// (`#FFB454` renders as `#FFC167`). Naming one space everywhere keeps the icon
    /// byte-identical to `SottoColor`, whose `Color(hex:)` is explicitly sRGB.
    private static let colorSpace = CGColorSpace(name: CGColorSpace.sRGB) ?? CGColorSpaceCreateDeviceRGB()

    private static func render(pixelSide: Int, artwork: AppIconArtwork) throws -> CGImage {
        guard let context = CGContext(
            data: nil,
            width: pixelSide,
            height: pixelSide,
            bitsPerComponent: 8,
            bytesPerRow: 0,
            space: colorSpace,
            bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue
        ) else {
            throw AppIconRenderError.contextUnavailable
        }
        // Flip to the artwork's top-left origin so "top of the gradient" means the top of
        // the icon, and the bar rects land where the geometry says they do.
        context.translateBy(x: 0, y: CGFloat(pixelSide))
        context.scaleBy(x: 1, y: -1)
        context.interpolationQuality = .high
        context.setAllowsAntialiasing(true)

        let side = CGFloat(pixelSide)
        let square = artwork.squareRect(canvasSide: side)
        let radius = artwork.cornerRadius(canvasSide: side)
        let tile = CGPath(
            roundedRect: square,
            cornerWidth: radius,
            cornerHeight: radius,
            transform: nil
        )

        // Everything is drawn inside the tile clip, so nothing can spill outside the
        // rounded square and the area around it stays transparent: the icon reads as an
        // app tile rather than a black square.
        context.saveGState()
        context.addPath(tile)
        context.clip()
        fillVertically(context, rect: square, from: AppIconPalette.canvasTop, to: AppIconPalette.canvasBottom)

        // The mark, gradient-filled as one shape so all five bars share a single ramp.
        let bars = artwork.barRects(canvasSide: side)
        guard let markBounds = bars.first.map({ bars.dropFirst().reduce($0) { $0.union($1) } }) else {
            throw AppIconRenderError.contextUnavailable
        }
        context.saveGState()
        for bar in bars {
            context.addPath(artwork.barPath(bar))
        }
        context.clip() // intersects the tile clip
        fillVertically(context, rect: markBounds, from: AppIconPalette.markTop, to: AppIconPalette.markBottom)
        context.restoreGState()
        context.restoreGState()

        guard let image = context.makeImage() else { throw AppIconRenderError.contextUnavailable }
        return image
    }

    /// Fills the clipped region with a top-to-bottom gradient between two hex colors.
    private static func fillVertically(_ context: CGContext, rect: CGRect, from top: UInt32, to bottom: UInt32) {
        guard let gradient = CGGradient(
            colorsSpace: colorSpace,
            colors: [color(top), color(bottom)] as CFArray,
            locations: [0, 1]
        ) else {
            context.setFillColor(color(bottom))
            context.fill(rect)
            return
        }
        context.drawLinearGradient(
            gradient,
            start: CGPoint(x: rect.midX, y: rect.minY),
            end: CGPoint(x: rect.midX, y: rect.maxY),
            options: [.drawsBeforeStartLocation, .drawsAfterEndLocation]
        )
    }

    /// Builds an opaque sRGB color from a `0xRRGGBB` literal, matching `Color(hex:)`.
    private static func color(_ hex: UInt32) -> CGColor {
        let components: [CGFloat] = [
            CGFloat((hex >> 16) & 0xFF) / 255.0,
            CGFloat((hex >> 8) & 0xFF) / 255.0,
            CGFloat(hex & 0xFF) / 255.0,
            1.0,
        ]
        guard let color = CGColor(colorSpace: colorSpace, components: components) else {
            return CGColor(red: components[0], green: components[1], blue: components[2], alpha: 1.0)
        }
        return color
    }

    private static func encodePNG(_ image: CGImage) throws -> Data {
        let data = NSMutableData()
        guard let destination = CGImageDestinationCreateWithData(
            data as CFMutableData,
            UTType.png.identifier as CFString,
            1,
            nil
        ) else {
            throw AppIconRenderError.encodingFailed
        }
        CGImageDestinationAddImage(destination, image, nil)
        guard CGImageDestinationFinalize(destination) else { throw AppIconRenderError.encodingFailed }
        return data as Data
    }
}

/// One image in a macOS `.iconset` directory.
public struct AppIconSlot: Sendable, Equatable {
    /// The nominal size in points, as it appears in the file name.
    public let pointSize: Int
    /// The backing scale factor (1 or 2).
    public let scale: Int

    /// Creates a slot.
    ///
    /// Arguments:
    ///     pointSize: The nominal size in points.
    ///     scale: The backing scale factor.
    public init(pointSize: Int, scale: Int) {
        self.pointSize = pointSize
        self.scale = scale
    }

    /// The rendered edge length in pixels.
    public var pixelSide: Int {
        pointSize * scale
    }

    /// The file name `iconutil` expects, for example `icon_128x128@2x.png`.
    public var fileName: String {
        let base = "icon_\(pointSize)x\(pointSize)"
        return scale == 1 ? "\(base).png" : "\(base)@\(scale)x.png"
    }
}

/// The `.iconset` directory that `iconutil` converts into `Sotto.icns`.
public enum AppIconSet {
    /// Every slot a macOS app icon ships, 16pt through 512pt at 1x and 2x.
    ///
    /// The names and sizes are Apple's; `iconutil` rejects a directory that deviates, and
    /// `AppIconTests` runs the real tool over a generated set to prove it does not.
    public static let slots: [AppIconSlot] = [16, 32, 128, 256, 512].flatMap { points in
        [AppIconSlot(pointSize: points, scale: 1), AppIconSlot(pointSize: points, scale: 2)]
    }

    /// Renders every slot into an `.iconset` directory, creating it if needed.
    ///
    /// Repeatable: an existing directory is written through, so re-running the packaging
    /// script over a dirty `dist/` is not an error.
    ///
    /// Arguments:
    ///     directory: The `.iconset` directory to fill.
    ///     artwork: The geometry to draw. Defaults to the Sotto icon.
    ///
    /// Throws: `AppIconRenderError` on a render failure, or a `FileManager`/`Data` error
    ///     if the directory or a file cannot be written.
    public static func write(to directory: URL, artwork: AppIconArtwork = .standard) throws {
        try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
        for slot in slots {
            let data = try AppIconRenderer.pngData(pixelSide: slot.pixelSide, artwork: artwork)
            try data.write(to: directory.appendingPathComponent(slot.fileName), options: .atomic)
        }
    }
}
