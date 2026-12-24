// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.ui.settings

/** The words of the Mac speech recognition setting, kept apart so tests can read them. */
internal object MacTranscriptionWords {
    const val SECTION = "Speech recognition"
    const val LABEL = "Use my Mac for speech recognition when connected"
    const val SUPPORT =
        "Your voice goes to your paired Mac only when it runs the speech recognizer and the " +
            "link is fast. Otherwise your phone keeps its own text."
    const val NOTICE_TITLE = "Your voice can go to your Mac"
    const val NOTICE_BODY =
        "If your paired Mac runs the speech recognizer, your voice goes to it for " +
            "transcription. The audio is decoded in memory and never stored there. Yes or no " +
            "confirmations stay on your phone. You can turn this off below."
    const val GOT_IT = "Got it"
    const val GOT_IT_DESCRIPTION = "Got it, hide this notice"

    /**
     * What TalkBack reads for the toggle row: the label, then what the switch does. No state word:
     * `toggleable` exposes on or off in the system's own language, so a baked-in English "on" would
     * be spoken twice.
     */
    const val TOGGLE_DESCRIPTION = "$LABEL. $SUPPORT"
}
