// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.voice.macstt

/**
 * Merges the Mac's text with the phone's at the end of a capture (`docs/specs/audio.md` section
 * 12.5). The Mac text becomes the capture's `rawFull` in the zipformer's form (so the fast path
 * and the name corrector see what they were built for) and its own punctuation and casing become
 * `finalText`. The phone's text is the fallback for every empty or failed step.
 */
object MacTextMerge {
    /**
     * The text a capture publishes.
     *
     * Arguments:
     *     rawFull: Uppercase, unpunctuated, name-corrected; the fast path reads it.
     *     finalText: The text for the model and the composer.
     *     usedMac: Whether the Mac's text was used.
     */
    class Merged(val rawFull: String?, val finalText: String?, val usedMac: Boolean)

    /**
     * Arguments:
     *     macText: The Mac's transcript, or null when it gave none.
     *     phoneRaw: The phone's name-corrected raw text, or null when its recognizer failed.
     *     phoneFinal: The phone's punctuated text, or null.
     *     correct: This capture's `SpeechBias.correct`: the name corrector over the whole contact book, unchanged.
     */
    fun merge(
        macText: String?,
        phoneRaw: String?,
        phoneFinal: String?,
        correct: (String) -> String,
    ): Merged {
        val phone = Merged(phoneRaw, phoneFinal, usedMac = false)
        val text = macText?.trim().orEmpty()
        val normalized = runCatching { MacTextNormalizer.normalizeOrNull(text) }.getOrNull()
        if (text.isEmpty() || normalized == null) return phone
        val corrected = runCatching { correct(normalized) }.getOrDefault(normalized)
        val final = if (corrected == normalized) text else applyRewrite(text, normalized, corrected)
        return Merged(corrected, final, usedMac = true)
    }

    /**
     * Carry the corrector's rewrite into the Mac's punctuated [text]. The rewrite touches the
     * words that differ between [before] and [after]; they are replaced inside the one whitespace
     * token of [text] that holds them, keeping that token's punctuation. When the words do not
     * map onto one token the Mac text is left as it was, never half rewritten.
     */
    private fun applyRewrite(
        text: String,
        before: String,
        after: String,
    ): String {
        val old = before.split(' ')
        val new = after.split(' ')
        var head = 0
        while (head < old.size && head < new.size && old[head] == new[head]) head++
        var tail = 0
        while (tail < old.size - head && tail < new.size - head &&
            old[old.size - 1 - tail] == new[new.size - 1 - tail]
        ) {
            tail++
        }
        val changedOld = head until old.size - tail
        val replacement =
            new.subList(head, new.size - tail)
                .joinToString(" ") { it.lowercase().replaceFirstChar(Char::uppercase) }
        val tokens = text.split(' ').toMutableList()
        var seen = 0
        for ((index, token) in tokens.withIndex()) {
            val count = MacTextNormalizer.normalize(token).split(' ').count(String::isNotEmpty)
            if (count > 0 && changedOld.first >= seen && changedOld.last < seen + count) {
                tokens[index] = rewriteToken(token, replacement)
                return tokens.joinToString(" ")
            }
            seen += count
        }
        return text
    }

    private val core = Regex("[\\p{L}']+")

    private fun rewriteToken(
        token: String,
        replacement: String,
    ): String = core.replaceFirst(token, Regex.escapeReplacement(replacement))
}
