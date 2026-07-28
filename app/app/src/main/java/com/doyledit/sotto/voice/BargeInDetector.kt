// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.voice

/**
 * Decides when the user has spoken over a reply so the voice loop can cut off TTS and start
 * a new turn (barge-in). During playback the microphone stays live, so the signal cannot be
 * raw loudness: the mic also hears the assistant's own voice. Instead this watches the
 * recognizer's live partial transcript. A confident onset is a minimum number of real
 * recognized characters, which a single stray token or a bit of speaker echo does not reach.
 *
 * The threshold is deliberately conservative; tuning it against real device echo cancellation
 * is on-device work.
 */
class BargeInDetector(
    private val minChars: Int = DEFAULT_MIN_CHARS,
) {
    /** True once [partialText] holds at least [minChars] letters or digits. */
    fun isOnset(partialText: String): Boolean = partialText.count { it.isLetterOrDigit() } >= minChars

    companion object {
        /** About two short words: enough to clear echo blips without feeling sluggish. */
        const val DEFAULT_MIN_CHARS = 6
    }
}
