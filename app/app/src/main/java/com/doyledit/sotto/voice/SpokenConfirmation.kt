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
 * The matcher works on whole words, so "yesterday" is not a yes and "nobody" is not a no, and it
 * never guesses: an answer that names both sides ("don't send it", "yes no") or neither is
 * [SpokenAnswer.UNCLEAR], which the session asks about once more and then treats as a no.
 */
object SpokenConfirmation {
    // Declared before the phrase lists, which are built with them.
    private val notWordCharacters = Regex("[^\\p{L}\\p{N}']+")
    private val numberToken = Regex("^\\+?\\d{3,}$")
    private val typedLabel = Regex("^(.+?) \\(([^,()]+)(?:, #(\\d+))?\\)$")
    private val sentenceEnd = charArrayOf('.', '!', '?')

    private val yesPhrases =
        listOf(
            "yes", "yeah", "yep", "send", "send it", "do it", "go ahead", "call", "call them", "sure",
            "ok", "okay",
        ).map(::words)

    private val noPhrases =
        listOf("no", "nope", "cancel", "stop", "don't", "dont", "do not", "never mind").map(::words)

    /**
     * Classify a final transcript as a yes, a no, or unclear.
     *
     * Arguments:
     *     transcript: What the recognizer heard, in any case and with any punctuation.
     */
    fun classify(transcript: String): SpokenAnswer {
        val heard = words(transcript)
        val yes = yesPhrases.any { heard.containsPhrase(it) }
        val no = noPhrases.any { heard.containsPhrase(it) }
        return when {
            yes && !no -> SpokenAnswer.YES
            no && !yes -> SpokenAnswer.NO
            else -> SpokenAnswer.UNCLEAR
        }
    }

    /**
     * The question the phone speaks before it listens, built on the phone from the tool and its
     * resolved arguments, so it names who a text or call really reaches.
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
                if (body.isEmpty()) "Text $who. Send it?" else "Text $who: ${asSentence(body)} Send it?"
            }
            "place_call" -> "Call $who?"
            else -> {
                val what = summary.trim().trimEnd { it in sentenceEnd }.trim().ifEmpty { "Run $tool" }
                "$what. Go ahead?"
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
}
