// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.ui

import android.net.Uri
import com.doyledit.sotto.ui.projects.ProjectViewModel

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
    Diagnostics("diagnostics"),
    Project("project/{${ProjectViewModel.PROJECT_ID_ARG}}"),
    ;

    companion object {
        /** The path that opens the project screen on [projectId]. */
        fun projectPath(projectId: String): String = "project/${Uri.encode(projectId)}"
    }
}
