// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import Foundation

/// How the model engine on this Mac compares with the version Sotto is tested with.
///
/// Data, not strings in views: the Services pane and the first-run step both render the
/// same value. It is deliberately never an error. A different engine still runs, so a
/// mismatch is a note, and an engine that cannot be read says nothing.
public enum EngineStatus: Sendable, Equatable {
    /// The engine is the pinned version.
    case matches
    /// The engine is a different version, older or newer.
    case differs(running: EngineVersion, pinned: EngineVersion)
    /// The engine binary on this Mac is a different version. Nothing says it is running, so
    /// the note says "installed".
    case differsInstalled(installed: EngineVersion, pinned: EngineVersion)
    /// No engine is installed where Sotto would launch one.
    case absent(pinned: EngineVersion)
    /// The engine's version could not be read (unreachable, or unparseable output).
    case unknown
    /// There is no pin to compare against (a development build).
    case unpinned

    /// A release page the operator can open to get the pinned engine.
    public struct Guide: Sendable, Equatable {
        /// The official release page for the pinned version.
        public let url: URL
        /// The button label.
        public let label: String
    }

    /// Compares a running engine with the pin.
    ///
    /// - Parameters:
    ///   - running: The engine's version, or nil when it could not be read.
    ///   - pin: The pinned version, or nil when the build has none.
    public static func assess(running: EngineVersion?, pin: EngineVersion?) -> EngineStatus {
        guard let pin else {
            return .unpinned
        }
        guard let running else {
            return .unknown
        }
        return running == pin ? .matches : .differs(running: running, pinned: pin)
    }

    /// Compares an installed engine binary, read from its own `--version`, with the pin.
    ///
    /// - Parameters:
    ///   - installed: The binary's version, or nil when it could not be read.
    ///   - pin: The pinned version, or nil when the build has none.
    public static func assess(installed: EngineVersion?, pin: EngineVersion?) -> EngineStatus {
        guard let pin else {
            return .unpinned
        }
        guard let installed else {
            return .unknown
        }
        return installed == pin ? .matches : .differsInstalled(installed: installed, pinned: pin)
    }

    /// The status for an engine that is not installed.
    ///
    /// - Parameter pin: The pinned version, or nil when the build has none.
    public static func absent(pin: EngineVersion?) -> EngineStatus {
        guard let pin else {
            return .unpinned
        }
        return .absent(pinned: pin)
    }

    /// The amber note to show, or nil when there is nothing to say.
    ///
    /// Names both versions without saying which is newer: an older engine may lack
    /// features, and a newer one has broken `think: false` for Gemma.
    public var note: String? {
        switch self {
        case let .differs(running, pinned):
            "Model engine \(running.text) is running; Sotto is tested with \(pinned.text)."
        case let .differsInstalled(installed, pinned):
            "Model engine \(installed.text) is installed; Sotto is tested with \(pinned.text)."
        case let .absent(pinned):
            "No model engine found. Sotto is tested with Ollama \(pinned.text)."
        case .matches, .unknown, .unpinned:
            nil
        }
    }

    /// The release page button, shown when the engine is absent or differs.
    public var guide: Guide? {
        switch self {
        case let .differs(_, pinned), let .differsInstalled(_, pinned), let .absent(pinned):
            URL(string: "https://github.com/ollama/ollama/releases/tag/v\(pinned.text)").map {
                Guide(url: $0, label: "Get Ollama \(pinned.text)")
            }
        case .matches, .unknown, .unpinned:
            nil
        }
    }
}
