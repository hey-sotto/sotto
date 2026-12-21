// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

import Foundation

/// Plain-language guidance about what each service does and what it lets the user do.
///
/// The user is not expected to know the stack. Keyed by the service's raw id (the
/// `ManagedService` raw value), so the presentation layer stays free of the model types.
enum ServiceGuide {
    /// One or two sentences: what the service is, and what running it enables.
    ///
    /// - Parameter id: The service's raw id (for example "ollama").
    /// - Returns: A plain-language summary, or an empty string for an unknown id.
    static func summary(forID id: String) -> String {
        switch id {
        case "ollama":
            "Runs the language model (Gemma 4) behind every reply. "
                + "Needed for any conversation, whether you type or talk."
        case "recognizer":
            "Turns audio from your paired phone into text on this Mac, held in memory only. "
                + "Off until you turn on Mac transcription in Models."
        case "kokoro":
            "Speaks sotto's replies out loud. "
                + "Needed only when you want answers read back to you."
        case "orchestrator":
            "The brain that runs the conversation, calls tools, and keeps your chats and memory. "
                + "Needed for everything, and it needs the Model engine running."
        case "sidecar":
            "The private, encrypted link to your phone. "
                + "Needed to pair and use sotto from your phone, not for using this Mac directly."
        default:
            ""
        }
    }
}
