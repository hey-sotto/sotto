// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.ui.conversation

/**
 * What a finished dictation does to the composer's text. The engine may wait up to a second for
 * the Mac's transcript after the owner taps stop; the owner can edit the box meanwhile. The
 * dictated text lands only when the box still holds what it held at stop, so an edit is never
 * overwritten.
 */
internal object ComposerDictation {
    /**
     * Arguments:
     *     current: The composer's text now.
     *     atStop: The composer's text when the owner tapped stop, or null when they did not (a
     *         hands-free end), in which case the dictation replaces the box as it always has.
     *     dictated: The finished text (the Mac's when it arrived in time, else the phone's).
     *
     * Returns:
     *     The text the composer should hold.
     */
    fun resolve(
        current: String,
        atStop: String?,
        dictated: String,
    ): String = if (atStop == null || current == atStop) dictated else current
}
