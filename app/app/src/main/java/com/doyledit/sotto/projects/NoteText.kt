// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.projects

/**
 * A note as the Mac stores it: every whitespace run (newlines included) is one space, and the
 * ends are trimmed.
 *
 * Arguments:
 *     content: The text as typed.
 */
fun normalizedNote(content: String): String =
    buildString {
        var gap = false
        for (char in content) {
            if (char.isWhitespace()) {
                gap = isNotEmpty()
            } else {
                if (gap) append(' ')
                gap = false
                append(char)
            }
        }
    }
