// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.ui

/** The app's navigation destinations. */
enum class Route(val path: String) {
    Onboarding("onboarding"),
    Conversation("conversation"),
    Tools("tools"),
    Settings("settings"),
    Pairing("pairing"),
    WakeWord("wakeword"),
    Enrollment("enrollment"),
    VoiceCommands("voice-commands"),
}
