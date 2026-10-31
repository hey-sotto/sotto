// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.voice

/** What the owner's spoken answer to a confirmation question meant. */
enum class SpokenAnswer { YES, NO, UNCLEAR }

/**
 * The pure half of confirming a high-risk tool out loud (docs/specs/tools.md section 3.4,
 * spoken confirmation): the read-back the phone speaks before it listens, and the matcher that
 * turns what the owner said into [SpokenAnswer].
 *
 * The matcher works on whole words and approves only a plain yes. Every word of the answer must
 * be a yes word ("yes", "send it", "go ahead") or filler ("please", "um", "Sotto"), so "send it
 * to Dad instead" or "sure, but change it" is never a yes, and neither is an echo of the
 * read-back ("Text Mom: ... Send it?"). A negation or hesitation word anywhere ("no", "not",
 * "wait", "instead", "later") is [SpokenAnswer.NO]. Anything else is [SpokenAnswer.UNCLEAR], which
 * the session asks about once more and then treats as a no. "Call" is deliberately not a yes
 * word: the read-back for a call says "Call Mom's mobile?", so a mic that caught it would
 * otherwise approve its own question.
 */
object SpokenConfirmation {
    // Declared before the phrase lists, which are built with them.
    private val notWordCharacters = Regex("[^\\p{L}\\p{N}']+")
    private val numberToken = Regex("^\\+?\\d{3,}$")
    private val typedLabel = Regex("^(.+?) \\(([^,()]+)(?:, #(\\d+))?\\)$")
    private val sentenceEnd = charArrayOf('.', '!', '?')

    private val yesPhrases =
        listOf("yes", "yeah", "yep", "yup", "sure", "ok", "okay", "send", "send it", "do it", "go ahead")
            .map(::words)

    private val fillerPhrases = listOf("please", "just", "it", "that", "them", "sotto", "um", "uh").map(::words)

    private val noPhrases =
        listOf(
            "no", "nope", "not", "cancel", "stop", "don't", "dont", "do not", "never mind", "wait", "hold",
            "hold on", "later", "instead", "maybe", "unsure", "don't know",
        ).map(::words)

    /**
     * Classify a final transcript as a yes, a no, or unclear.
     *
     * Arguments:
     *     transcript: What the recognizer heard, in any case and with any punctuation.
     */
    fun classify(transcript: String): SpokenAnswer {
        val heard = words(transcript)
        return when {
            noPhrases.any { heard.containsPhrase(it) } -> SpokenAnswer.NO
            isPlainYes(heard) -> SpokenAnswer.YES
            else -> SpokenAnswer.UNCLEAR
        }
    }

    /**
     * The one re-ask after an unclear answer, naming the tool's own action but asking for "yes",
     * so it invites only a word the strict matcher accepts ("call" is not one).
     *
     * Arguments:
     *     tool: The tool `name` being confirmed.
     */
    fun reask(tool: String): String =
        when (tool) {
            "send_sms" -> "Sorry, say yes to send it, or cancel?"
            "place_call" -> "Sorry, say yes to call, or cancel?"
            else -> "Sorry, say yes to go ahead, or cancel?"
        }

    /**
     * The question the phone speaks before it listens, built on the phone from the tool and its
     * resolved arguments, so it names who a text or call really reaches.
     *
     * Every question ends in ", yes or no?". A tail such as "Send it?" or "Go ahead?" is a
     * complete yes on its own, and over Bluetooth output latency the last half second of the
     * question can still be playing when the mic opens; ending on "no" means every tail of the
     * question, from its last word to the whole text, reads as a no, never a yes.
     *
     * Arguments:
     *     tool: The tool `name` about to run.
     *     args: The resolved arguments, flattened to strings.
     *     contactLabel: The recipient as it should be spoken ([spokenRecipient]), or null to fall
     *         back to the number in `to`.
     *     summary: The Mac's one-line summary, used for a tool with no read-back of its own.
     */
    fun readBack(
        tool: String,
        args: Map<String, String>,
        contactLabel: String?,
        summary: String = "",
    ): String {
        val who = contactLabel?.takeIf(String::isNotBlank) ?: args["to"]?.let(::spokenRecipient) ?: "this number"
        return when (tool) {
            "send_sms" -> {
                val body = args["body"]?.trim().orEmpty()
                val message = if (body.isEmpty()) "Text $who." else "Text $who: ${asSentence(body)}"
                "$message Send it, yes or no?"
            }
            "place_call" -> "Call $who, yes or no?"
            else -> {
                val what = summary.trim().trimEnd { it in sentenceEnd }.trim().ifEmpty { "Run $tool" }
                "$what. Go ahead, yes or no?"
            }
        }
    }

    /**
     * The recipient the phone resolved (`Mom (mobile) +14155550123`, or the bare number) as it
     * should be spoken: the label read naturally ("Mom's mobile") with the digits dropped, or the
     * number spelled digit by digit when there is no label, so the voice does not read it as one
     * huge number. Returns null when there is no recipient.
     *
     * Arguments:
     *     recipient: [com.doyledit.sotto.tools.ConfirmationRequest.recipient].
     */
    fun spokenRecipient(recipient: String?): String? {
        val text = recipient?.trim()?.takeIf(String::isNotEmpty) ?: return null
        val tokens = text.split(' ')
        val label =
            if (tokens.size > 1 && numberToken.matches(tokens.last())) {
                tokens.dropLast(1).joinToString(" ")
            } else {
                text
            }
        val typed = typedLabel.matchEntire(label)
        return when {
            numberToken.matches(label) -> label.filter(Char::isDigit).toList().joinToString(" ")
            typed == null -> label
            else -> {
                val (name, kind, ordinal) = typed.destructured
                val spoken = "$name's ${kind.trim()}"
                if (ordinal.isEmpty()) spoken else "$spoken, number $ordinal"
            }
        }
    }

    /** A message body ending as a sentence, keeping its own closing punctuation if it has one. */
    private fun asSentence(body: String): String = if (body.last() in sentenceEnd) body else "$body."

    private fun words(text: String): List<String> =
        text
            .lowercase()
            .replace('’', '\'')
            .replace("o.k.", "ok")
            .split(notWordCharacters)
            .map { it.trim('\'') }
            .filter(String::isNotEmpty)

    private fun List<String>.containsPhrase(phrase: List<String>): Boolean =
        phrase.isNotEmpty() && windowed(phrase.size).any { it == phrase }

    /**
     * Whether [heard] is made only of yes words and filler, with at least one yes word. Read left
     * to right, taking the longest phrase that fits at each word ("send it" before "send").
     */
    private fun isPlainYes(heard: List<String>): Boolean {
        var index = 0
        var sawYes = false
        while (index < heard.size) {
            val yes = longestAt(heard, index, yesPhrases)
            val filler = longestAt(heard, index, fillerPhrases)
            val step = maxOf(yes, filler)
            if (step == 0) return false
            if (yes >= filler) sawYes = true
            index += step
        }
        return sawYes
    }

    /** The length of the longest of [phrases] that starts at [index] in [heard], or 0. */
    private fun longestAt(
        heard: List<String>,
        index: Int,
        phrases: List<List<String>>,
    ): Int =
        phrases
            .filter { phrase ->
                index + phrase.size <= heard.size && heard.subList(index, index + phrase.size) == phrase
            }
            .maxOfOrNull { it.size } ?: 0
}
