// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.voice

import com.k2fsa.sherpa.onnx.OfflinePunctuation
import com.k2fsa.sherpa.onnx.OnlinePunctuation

/**
 * Turn a raw zipformer transcript (uppercase, unpunctuated) into readable text: the
 * CT-Transformer [punct] places punctuation on lowercased input, [restoreCase] handles
 * sentence-start and "I" capitals, and the [case] truecaser's proper-noun/acronym
 * capitals are grafted on. Degrades gracefully when either model is missing.
 */
internal fun punctuate(
    punct: OfflinePunctuation?,
    case: OnlinePunctuation?,
    text: String,
): String {
    if (text.isBlank()) return text
    val lowered = text.lowercase()
    val punctuated =
        if (punct == null) {
            lowered
        } else {
            runCatching { punct.addPunctuation(lowered) }.getOrDefault(lowered).ifBlank { lowered }
        }
    val cased = restoreCase(normalizePunctuation(punctuated))
    return applyIntrinsicCase(cased, intrinsicCapitals(case, lowered))
}

/**
 * Words the truecasing model capitalizes in mid-sentence position, keyed by their lowercase
 * form: proper nouns, acronyms, and the like. Sentence-initial capitals are ignored (those
 * are just sentence starts, which the CT-Transformer's own boundaries handle), as is "I".
 */
private fun intrinsicCapitals(
    case: OnlinePunctuation?,
    lowered: String,
): Map<String, String> {
    val cased =
        case
            ?.takeIf { lowered.isNotBlank() }
            ?.let { runCatching { it.addPunctuation(lowered) }.getOrNull() }
            ?: return emptyMap()
    val capitals = HashMap<String, String>()
    var sentenceStart = true
    for (token in cased.split(Regex("\\s+"))) {
        val word = token.trim { !it.isLetter() && it != '\'' }
        if (word.isNotEmpty()) {
            if (word[0].isUpperCase() && !sentenceStart && word != "I") {
                capitals[word.lowercase()] = word
            }
            sentenceStart = false
        }
        if (token.any { it == '.' || it == '!' || it == '?' }) sentenceStart = true
    }
    return capitals
}

/** Restore intrinsic capitals onto the punctuated text, matching words case-insensitively. */
private fun applyIntrinsicCase(
    text: String,
    capitals: Map<String, String>,
): String {
    if (capitals.isEmpty()) return text
    return text.split(" ").joinToString(" ") { token ->
        val word = token.trim { !it.isLetter() && it != '\'' }
        val replacement = capitals[word.lowercase()]
        if (word.isNotEmpty() && replacement != null) token.replaceFirst(word, replacement) else token
    }
}

/**
 * The zh-en CT-Transformer emits full-width CJK punctuation and spaces it out. Map it to
 * ASCII, drop spaces before punctuation, and collapse whitespace so the text reads as
 * plain English (and so [restoreCase] can find ASCII sentence terminators).
 */
private fun normalizePunctuation(text: String): String {
    val ascii = StringBuilder(text.length)
    for (char in text) ascii.append(CJK_PUNCTUATION[char] ?: char)
    return ascii.toString()
        .replace(Regex("\\s+([.,?!;:])"), "$1") // no space before punctuation
        .replace(Regex("([.,?!;:])(?=\\S)"), "$1 ") // one space after it (CJK glues the next word)
        .replace(Regex("\\s{2,}"), " ") // collapse any runs
        .trim()
}

private val CJK_PUNCTUATION =
    mapOf(
        '。' to '.',
        '，' to ',',
        '、' to ',',
        '？' to '?',
        '！' to '!',
        '；' to ';',
        '：' to ':',
    )

/**
 * Capitalize the first letter of each sentence and standalone "i". The CT-Transformer
 * model restores punctuation but not case, and it works on lowercased input, so this
 * gives back readable casing. Proper nouns are not recovered.
 */
private fun restoreCase(text: String): String {
    if (text.isBlank()) return text
    val out = StringBuilder(text.length)
    var capitalizeNext = true
    for (char in text) {
        if (capitalizeNext && char.isLetter()) {
            out.append(char.uppercaseChar())
            capitalizeNext = false
        } else {
            out.append(char)
            if (char == '.' || char == '!' || char == '?') capitalizeNext = true
        }
    }
    return Regex("\\bi\\b").replace(out.toString(), "I")
}
