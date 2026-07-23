// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.llm

/**
 * Removes Gemma turn markers from a reply that arrives fragment by fragment.
 *
 * A marker is several tokens long, so the runtime can split one across two fragments.
 * Stripping each fragment on its own would let `<end_of` and `_turn>` through separately,
 * which is precisely what would render in the transcript and be spoken aloud. This filter
 * therefore holds back the trailing characters that could still turn out to be the start
 * of a marker and releases them once the next fragment settles the question.
 *
 * Not thread-safe: one instance belongs to one turn.
 */
class TurnMarkerFilter {
    private var held = ""

    /**
     * Feed one generated fragment.
     *
     * @param fragment the raw fragment from the runtime.
     * @return the text that is safe to emit now, possibly empty.
     */
    fun push(fragment: String): String {
        val cleaned = GemmaPrompt.stripTurnMarkers(held + fragment)
        val hold = partialMarkerLength(cleaned)
        held = cleaned.takeLast(hold)
        return cleaned.dropLast(hold)
    }

    /**
     * End the turn, releasing anything still held back because it might have become a
     * marker. Generation stopped, so it never will.
     *
     * @return the remaining text, possibly empty.
     */
    fun flush(): String {
        val remaining = held
        held = ""
        return remaining
    }

    /** The length of [text]'s longest suffix that is a proper prefix of some marker. */
    private fun partialMarkerLength(text: String): Int {
        val longest = minOf(GemmaPrompt.LONGEST_MARKER - 1, text.length)
        for (length in longest downTo 1) {
            val suffix = text.takeLast(length)
            if (GemmaPrompt.startsAMarker(suffix)) return length
        }
        return 0
    }
}
