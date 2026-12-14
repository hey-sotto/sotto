// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.ui.conversation

/** The shape of the composer pill. */
internal enum class ComposerLayout {
    /** One line: the field, then the mic, then voice mode. */
    Compact,

    /** The field across the full width, with Think harder, the mic and Send or voice mode below it. */
    Expanded,
    ;

    companion object {
        /**
         * Pick the shape. A draft, a focused field (so Think harder can be set before typing) or
         * a Think harder that is on expands it; a resting empty composer is one line.
         */
        fun of(
            hasText: Boolean,
            focused: Boolean,
            thinkOn: Boolean,
        ): ComposerLayout = if (hasText || focused || thinkOn) Expanded else Compact
    }
}
