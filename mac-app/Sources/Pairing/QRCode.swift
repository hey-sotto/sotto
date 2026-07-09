// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import CoreGraphics
import CoreImage
import Foundation

/// Renders a pairing ticket as a QR code (transport.md section 4).
///
/// The Mac has a screen and the phone has a camera, so the ticket travels as a QR code
/// the phone scans. The generator is CoreImage's `CIQRCodeGenerator`; the output is a
/// crisp, nearest-neighbor-scalable bitmap.
public enum QRCode {
    /// Generates a QR code bitmap for a string.
    ///
    /// - Parameters:
    ///   - string: The payload to encode, the base32 iroh ticket in practice.
    ///   - scale: How many output pixels per QR module. Larger is sharper on screen.
    /// - Returns: The bitmap, or nil for an empty string or if generation fails.
    public static func cgImage(for string: String, scale: CGFloat = 10) -> CGImage? {
        guard !string.isEmpty, let filter = CIFilter(name: "CIQRCodeGenerator") else {
            return nil
        }
        filter.setValue(Data(string.utf8), forKey: "inputMessage")
        filter.setValue("M", forKey: "inputCorrectionLevel")
        guard let output = filter.outputImage else {
            return nil
        }
        let scaled = output.transformed(by: CGAffineTransform(scaleX: scale, y: scale))
        return CIContext().createCGImage(scaled, from: scaled.extent)
    }
}
