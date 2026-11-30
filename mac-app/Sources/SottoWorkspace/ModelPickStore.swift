// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import Foundation

/// The model the orchestrator starts on, as the first run sees it.
///
/// The orchestrator already persists the model an app picked in a small JSON file
/// (`SOTTO_MODEL_PREFS_FILE`, default `model_prefs.json` in its data directory). The first
/// run has to choose before the brain is up, so it writes that same file rather than
/// inventing a second place for the choice. A seam, so the unit gate touches no disk.
public protocol ModelPickStore: Sendable {
    /// The pick on file, or nil when nothing has been picked.
    func current() -> String?

    /// Records a pick, or clears it with nil.
    func save(_ tag: String?) throws
}

/// `ModelPickStore` over the orchestrator's prefs file.
///
/// Same schema as the server's writer (`{"active": <tag or null>}`) and an atomic
/// write (a uniquely named sibling temp file renamed into place), so a crash cannot leave a half-written
/// file that reads back corrupt. The server sets no explicit file mode, and neither does
/// this (the data directory is the user's own).
public struct FileModelPickStore: ModelPickStore {
    private let file: URL

    /// The default location, matching `db.default_data_dir` on macOS. Absolute, and never
    /// the working directory (launchd starts a service in `/`).
    public static var defaultFile: URL {
        FileManager.default.homeDirectoryForCurrentUser
            .appendingPathComponent("Library/Application Support/SOTTO", isDirectory: true)
            .appendingPathComponent("model_prefs.json")
    }

    /// Creates a store.
    ///
    /// - Parameter file: The prefs file. Defaults to the orchestrator's own location.
    public init(file: URL = FileModelPickStore.defaultFile) {
        self.file = file
    }

    public func current() -> String? {
        guard let data = try? Data(contentsOf: file),
              let object = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
              let active = object["active"] as? String,
              !active.isEmpty
        else {
            return nil
        }
        return active
    }

    public func save(_ tag: String?) throws {
        let directory = file.deletingLastPathComponent()
        try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
        let body: [String: Any] = ["active": tag as Any? ?? NSNull()]
        let data = try JSONSerialization.data(withJSONObject: body)
        // `.atomic` writes a uniquely named temp file in the same directory and renames it, so
        // it never shares a temp name with the server's own writer (`model_prefs.json.tmp`).
        try data.write(to: file, options: .atomic)
    }
}
