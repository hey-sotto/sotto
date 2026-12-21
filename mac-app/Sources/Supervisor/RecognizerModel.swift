// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

import Foundation

/// The speech model the Mac recognizer runs, and where it lives.
///
/// This is the one place the model's name, source and hash are written. The archive is the
/// upstream k2-fsa sherpa-onnx release asset (not a copy of ours), pinned by SHA-256, and it
/// never ships inside the app bundle: enabling Mac transcription downloads it once.
public enum RecognizerModel {
    /// The folder the archive unpacks to, and the folder the service reads.
    public static let directoryName = "sherpa-onnx-nemo-parakeet-tdt-0.6b-v2-int8"
    /// The release asset's file name.
    public static let archiveName = "\(directoryName).tar.bz2"
    /// The upstream release asset.
    public static let downloadURL = URL(
        string: "https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/\(archiveName)"
    )!
    /// SHA-256 of the archive. It matches the digest GitHub publishes for the asset.
    public static let sha256 = "6fc4426b54aa549a0019b8a75b8dea59164e71790a37ac56a045ad57f915f714"
    /// The archive's exact size in bytes: the `Content-Length` of the pinned release asset, which
    /// is also the `size` GitHub lists for it. The install needs room for about twice this plus
    /// `freeSpaceMargin`, and aborts a download that runs past `maxArchiveBytes`.
    public static let archiveBytes: Int64 = 482_440_461
    /// How far a download may run past `archiveBytes` before it is cut off, as a divisor (5%).
    public static let archiveToleranceDivisor: Int64 = 20
    /// The most a download of the pinned archive may write: its size plus the tolerance.
    public static let maxArchiveBytes: Int64 = cap(for: archiveBytes)

    /// The download cap for an archive of `archiveBytes`: the size plus the tolerance.
    public static func cap(for archiveBytes: Int64) -> Int64 {
        archiveBytes + archiveBytes / archiveToleranceDivisor
    }

    /// Free space kept beyond the archive and its unpacked copy.
    public static let freeSpaceMargin: Int64 = 200_000_000
    /// The files the service needs inside the model directory.
    public static let requiredFiles = [
        "encoder.int8.onnx", "decoder.int8.onnx", "joiner.int8.onnx", "tokens.txt",
    ]

    /// `~/Library/Application Support/SOTTO/recognizer`, where the model is kept.
    public static var supportDirectory: URL {
        FileManager.default.homeDirectoryForCurrentUser
            .appendingPathComponent("Library/Application Support/SOTTO/recognizer", isDirectory: true)
    }

    /// The directory handed to the service as `SOTTO_RECOGNIZER_MODEL_DIR`.
    public static var installDirectory: URL {
        supportDirectory.appendingPathComponent(directoryName, isDirectory: true)
    }
}
