// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.voice.macstt

import com.doyledit.sotto.voice.bias.TranscriptNameCorrector.NameSlot

/**
 * Merges the Mac's text with the phone's at the end of a capture (`docs/specs/audio.md` section
 * 12.5). The Mac text becomes the capture's `rawFull` in the zipformer's form (so the fast path
 * and the name corrector see what they were built for) and its own punctuation and casing become
 * `finalText`. The phone's text is the fallback for every empty or failed step. When the Mac's
 * name slot names no contact and the phone's does, the phone's name words are spliced in (section
 * 5.5 of the Mac STT design): the Mac keeps everything else.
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
     *     nameSlot: This capture's `SpeechBias.nameSlot`; the default reads no slot, so nothing is spliced.
     */
    fun merge(
        macText: String?,
        phoneRaw: String?,
        phoneFinal: String?,
        correct: (String) -> String,
        nameSlot: (String) -> NameSlot? = { null },
    ): Merged {
        val phone = Merged(phoneRaw, phoneFinal, usedMac = false)
        val text = macText?.trim().orEmpty()
        val normalized = runCatching { MacTextNormalizer.normalizeOrNull(text) }.getOrNull()
        if (text.isEmpty() || normalized == null) return phone
        val corrected = runCatching { correct(normalized) }.getOrDefault(normalized)
        val final = if (corrected == normalized) text else applyRewrite(text, normalized, corrected)
        val spliced = runCatching { spliceName(final, corrected, phoneRaw, correct, nameSlot) }.getOrNull()
        return Merged(spliced?.first ?: corrected, spliced?.second ?: final, usedMac = true)
    }

    /**
     * The Mac's raw and final text with the phone's resolved name words in place of the Mac's slot
     * words, or null to leave the Mac text. Only when the Mac's slot names no contact and the
     * phone's does. The same number of leading Mac words is replaced, and only when each is one
     * whole token of [final]; otherwise nothing changes, never a half rewrite.
     */
    private fun spliceName(
        final: String,
        raw: String,
        phoneRaw: String?,
        correct: (String) -> String,
        nameSlot: (String) -> NameSlot?,
    ): Pair<String, String>? {
        val macSlot = nameSlot(raw)?.takeIf { it.resolved == null }
        val span = if (macSlot == null) null else phoneRaw?.let { nameSlot(correct(it)) }?.resolved
        val words = raw.split(' ')
        val tokens = if (macSlot == null || span == null) null else spliceTokens(final, words.size, macSlot.start, span)
        return if (macSlot == null || span == null || tokens == null) {
            null
        } else {
            (words.take(macSlot.start) + span + words.drop(macSlot.start + span.size)).joinToString(" ") to tokens
        }
    }

    /** [final] with the [span] words in place of the tokens at word [first], or null unless each is one whole token. */
    private fun spliceTokens(
        final: String,
        wordCount: Int,
        first: Int,
        span: List<String>,
    ): String? {
        val tokens = final.split(' ').toMutableList()
        val counts = tokens.map { wordCount(it) }
        val last = first + span.size
        var whole = last <= wordCount && counts.sum() == wordCount
        var word = 0
        for ((index, count) in counts.withIndex()) {
            if (whole && word < last && word + count > first) {
                whole = count == 1 && word >= first
                val position = word - first
                if (whole && MacTextNormalizer.normalize(tokens[index]) != span[position]) {
                    tokens[index] = rewriteToken(tokens[index], capitalized(span[position]), position == span.size - 1)
                }
            }
            word += count
        }
        return if (whole) tokens.joinToString(" ") else null
    }

    private fun wordCount(token: String): Int = MacTextNormalizer.normalize(token).split(' ').count(String::isNotEmpty)

    private fun capitalized(word: String): String = word.lowercase().replaceFirstChar(Char::uppercase)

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
                .joinToString(" ") { capitalized(it) }
        val tokens = text.split(' ').toMutableList()
        var seen = 0
        for ((index, token) in tokens.withIndex()) {
            val count = wordCount(token)
            if (count > 0 && changedOld.first >= seen && changedOld.last < seen + count) {
                tokens[index] = rewriteToken(token, replacement)
                return tokens.joinToString(" ")
            }
            seen += count
        }
        return text
    }

    private val core = Regex("[\\p{L}']+")

    /** [replacement] in place of the letters of [token], keeping its trailing punctuation only when [keepTail]. */
    private fun rewriteToken(
        token: String,
        replacement: String,
        keepTail: Boolean = true,
    ): String {
        val match = core.find(token) ?: return token
        val tail = if (keepTail) token.substring(match.range.last + 1) else ""
        return token.substring(0, match.range.first) + replacement + tail
    }
}
