// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import Foundation

/// A native service the mac-app supervises on the Mac mini.
///
/// The Mac runs the model engine and speech stack natively (Docker on macOS cannot
/// reach the Apple GPU), so the menu-bar app is the process supervisor for them.
public enum ManagedService: String, CaseIterable, Sendable {
    /// The model engine (Gemma 4 via Ollama on Metal).
    case ollama
    /// Native Parakeet speech-to-text on the Neural Engine.
    case parakeet
    /// Kokoro streaming text-to-speech.
    case kokoro
    /// The FastAPI orchestrator (the brain and the contract).
    case orchestrator
    /// The iroh transport sidecar (listen mode).
    case sidecar

    /// A human-readable name for the menu and settings UI.
    public var displayName: String {
        switch self {
        case .ollama: "Model engine (Ollama)"
        case .parakeet: "Speech to text (Parakeet)"
        case .kokoro: "Text to speech (Kokoro)"
        case .orchestrator: "Orchestrator"
        case .sidecar: "Transport (sidecar)"
        }
    }
}

/// The lifecycle state of a supervised service.
public enum ServiceState: Sendable, Equatable {
    /// Not launched, or cleanly stopped.
    case stopped
    /// Launched and waiting to pass its readiness check.
    case starting
    /// Alive and (if it has a health probe) passing it.
    case running
    /// Launch failed, readiness never passed, or the restart budget ran out.
    case failed
}

public extension ServiceState {
    /// A short, lowercase human label for the state.
    ///
    /// Used by the menu and accessibility text so the wording lives in one place
    /// rather than being re-spelled in the view.
    var label: String {
        switch self {
        case .stopped: "stopped"
        case .starting: "starting"
        case .running: "running"
        case .failed: "failed"
        }
    }
}
