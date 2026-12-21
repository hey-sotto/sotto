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
     * phone's does, and only when the Mac's span can be bounded: [spanLength] must find exactly
     * one length whose following words match the phone's. Each replaced Mac word must be one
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
        val phoneText = if (macSlot == null || phoneRaw == null) null else correct(phoneRaw)
        val phoneSlot = phoneText?.let(nameSlot)
        val span = phoneSlot?.resolved
        val words = raw.split(' ')
        val phone = phoneText?.split(' ')?.filter(String::isNotEmpty).orEmpty()
        val tail = phone.drop((phoneSlot?.start ?: 0) + (span?.size ?: 0))
        val length = if (macSlot == null || span == null) null else spanLength(words, macSlot.start, span.size, tail)
        val tokens = if (length == null) null else spliceTokens(final, words.size, macSlot!!.start, length, span!!)
        val rawSpliced = tokens?.let { words.take(macSlot!!.start) + span!! + words.drop(macSlot.start + length!!) }
        return if (tokens == null || rawSpliced == null) null else rawSpliced.joinToString(" ") to tokens
    }

    /**
     * How many Mac words, from [first], are the name: the one length (1 to [spanSize] plus
     * [EXTRA_WORDS]) after which the Mac's next words equal the phone's [tail] (the first
     * [TAIL_WORDS] of it), or after which the Mac text ends when the phone's tail is empty. Null
     * unless exactly one length aligns.
     */
    private fun spanLength(
        words: List<String>,
        first: Int,
        spanSize: Int,
        tail: List<String>,
    ): Int? {
        val compared = tail.take(TAIL_WORDS)
        val aligned =
            (1..spanSize + EXTRA_WORDS).filter { length ->
                val end = first + length
                end <= words.size &&
                    if (tail.isEmpty()) end == words.size else words.drop(end).take(compared.size) == compared
            }
        return aligned.singleOrNull()
    }

    /**
     * [final] with the [span] words in place of the [length] tokens at word [first], or null
     * unless each replaced word is one whole token. The first token's leading punctuation and the
     * last replaced token's trailing punctuation stay; a word equal to the phone's at the same
     * position stays as written (`Dr.`) unless it is the span's last word and the last token.
     */
    private fun spliceTokens(
        final: String,
        wordCount: Int,
        first: Int,
        length: Int,
        span: List<String>,
    ): String? {
        val tokens = final.split(' ')
        val counts = tokens.map { wordCount(it) }
        val covered = coveredTokens(counts, first, first + length)
        val whole =
            first + length <= wordCount && counts.sum() == wordCount && covered.size == length &&
                covered.all { counts[it] == 1 && core.containsMatchIn(tokens[it]) }
        return if (whole) {
            val replaced = replacement(covered.map { tokens[it] }, span)
            (tokens.take(covered.first()) + replaced + tokens.drop(covered.last() + 1)).joinToString(" ")
        } else {
            null
        }
    }

    /** The indices of the tokens that hold words [first] until [end], or sit between them. */
    private fun coveredTokens(
        counts: List<Int>,
        first: Int,
        end: Int,
    ): List<Int> {
        var word = 0
        return counts.withIndex().filter { (_, count) ->
            (word < end && word + count > first).also { word += count }
        }.map { it.index }
    }

    /** The [span] words as tokens in place of the Mac's [old] tokens, which each hold one word with letters. */
    private fun replacement(
        old: List<String>,
        span: List<String>,
    ): List<String> {
        val tail = old.last().let { it.substring(core.find(it)!!.range.last + 1) }
        return span.mapIndexed { i, word ->
            val source = old.getOrNull(i)
            val isLast = i == span.size - 1
            val closing = if (isLast) tail else ""
            val keep = source != null && MacTextNormalizer.normalize(source) == word
            when {
                keep && (!isLast || old.size == span.size) -> source!!
                source == null -> capitalized(word) + closing
                else -> rewriteToken(source, capitalized(word), false) + closing
            }
        }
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

    private const val TAIL_WORDS = 2
    private const val EXTRA_WORDS = 2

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
