// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

import Foundation

/// A native service the mac-app supervises on the Mac mini.
///
/// The Mac runs the model engine and speech stack natively (Docker on macOS cannot
/// reach the Apple GPU), so the menu-bar app is the process supervisor for them.
public enum ManagedService: String, CaseIterable, Sendable {
    /// The model engine (Gemma 4 via Ollama on Metal).
    case ollama
    /// The Mac recognizer: speech-to-text for audio a paired phone sends, opt-in.
    case recognizer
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
        case .recognizer: "Mac transcription"
        case .kokoro: "Text to speech (Kokoro)"
        case .orchestrator: "Orchestrator"
        case .sidecar: "Transport (sidecar)"
        }
    }

    /// Whether the appliance requires this service to be healthy.
    ///
    /// On-device STT/TTS is canonical (#242), so the phone does speech locally and the
    /// Mac never has to transcribe or synthesize on the hot path. That makes the model
    /// engine, the orchestrator, and the transport sidecar the required fleet, and the
    /// Mac speech services optional: the recognizer runs only after the owner enables Mac
    /// transcription, Kokoro backs the unused Mac fused `/v1/voice/turn` fallback, neither is
    /// launched by default, and their absence is not an unhealthy state.
    public var isRequired: Bool {
        switch self {
        case .ollama, .orchestrator, .sidecar: true
        case .recognizer, .kokoro: false
        }
    }

    /// The services the appliance must run, in menu order.
    public static var requiredServices: [ManagedService] {
        allCases.filter(\.isRequired)
    }

    /// The opt-in services (the Mac speech stack), in menu order.
    public static var optionalServices: [ManagedService] {
        allCases.filter { !$0.isRequired }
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
    /// Left alone on purpose: an engine autobump lock is held, so the supervisor neither
    /// restarts the service nor touches its plist until the lock is gone or stale.
    case heldByAutobump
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
        case .heldByAutobump: "held by autobump"
        }
    }
}
