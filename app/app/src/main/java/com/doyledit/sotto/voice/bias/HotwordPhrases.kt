// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.voice.bias

import com.doyledit.sotto.tools.ContactEntry
import java.text.Normalizer
import java.util.Locale

/**
 * Builds the per-utterance hotword list that biases the streaming recognizer toward commands and
 * contact names (issue #450).
 *
 * The rules come from the #450 investigation, and each one guards a measured failure:
 *
 * - Names are only ever anchored to a command phrase (`TEXT JANE DOE`), never boosted bare,
 *   because a bare `DAD` or `SARAH` gets inserted into unrelated speech ("set a timer" became
 *   "SARAH TIMER").
 * - A contact saved as two or more words gets its full name only, never a first-name phrase.
 *   sherpa's context graph pays out a phrase's bonus when it completes and returns to the root,
 *   so `TEXT JANE` would switch `TEXT JANE DOE` off (it cost 20 points). Full-name phrases still
 *   help when only the first name is said.
 * - One-word phrases come only from one-word contacts and nicknames, and one is dropped when it
 *   is a prefix of another included name (`MO` against `MOM`), for the same reason.
 * - Every phrase is uppercase ASCII. The model's vocabulary is uppercase and sherpa silently
 *   ignores a lowercase or mixed-case phrase, so accents are folded (`JOSÉ` becomes `JOSE`),
 *   hyphens and other punctuation become spaces, apostrophes stay (they are a real token), and
 *   a name with any other letter or a digit is left out rather than boosted half-spelled.
 */
object HotwordPhrases {
    /** The fixed command phrases, boosted on every utterance. */
    val COMMAND_PHRASES: List<String> = listOf("SET A TIMER", "SET AN ALARM", "REMIND ME")

    /** The commands each contact name is anchored to. */
    val NAME_COMMANDS: List<String> = listOf("TEXT", "CALL", "SEND A MESSAGE TO")

    /** The separator sherpa's `createStream(hotwords)` splits phrases on. */
    const val SEPARATOR: String = "/"

    /** Fewest letters a one-word name needs before it is worth a phrase of its own. */
    private const val MIN_NAME_LETTERS = 2

    private val COMBINING_MARKS = Regex("""\p{Mn}+""")

    /**
     * The phrases for [contacts]: the command phrases, then each contact's names anchored to every
     * name command, in the order the contacts were given.
     *
     * Arguments:
     *     contacts: The contacts to boost, already selected and capped.
     */
    fun build(contacts: List<ContactEntry>): List<String> {
        val names =
            contacts
                .flatMap { listOf(it.displayName) + it.nicknames }
                .mapNotNull(::normalize)
                .distinct()
        val kept =
            names.filter { name ->
                ' ' in name ||
                    (name.length >= MIN_NAME_LETTERS && names.none { other -> other != name && other.startsWith(name) })
            }
        return COMMAND_PHRASES + kept.flatMap { name -> NAME_COMMANDS.map { "$it $name" } }
    }

    /** [phrases] in the `/`-separated form `OnlineRecognizer.createStream` takes. */
    fun encode(phrases: List<String>): String = phrases.joinToString(SEPARATOR)

    /**
     * [raw] as the recognizer spells it: uppercase A to Z and apostrophes, single spaces. Null
     * when nothing is left, or when it holds a letter or digit the vocabulary cannot spell (a
     * digit is said as a word, and `Ø` has no ASCII fold), since a half-spelled name would boost
     * the wrong sound.
     *
     * Arguments:
     *     raw: A contact name as saved.
     */
    fun normalize(raw: String): String? {
        val folded =
            COMBINING_MARKS
                .replace(Normalizer.normalize(raw, Normalizer.Form.NFKD), "")
                .replace('’', '\'')
                .replace('‘', '\'')
                .uppercase(Locale.ROOT)
        val out = StringBuilder()
        for (c in folded) {
            when {
                c in 'A'..'Z' || c == '\'' -> out.append(c)
                c.isLetterOrDigit() -> return null
                else -> out.append(' ')
            }
        }
        return out
            .split(' ')
            .map { it.trim('\'') }
            .filter(String::isNotEmpty)
            .joinToString(" ")
            .ifEmpty { null }
    }
}
