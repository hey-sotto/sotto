// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.voice.bias

import com.doyledit.sotto.tools.ContactEntry

/**
 * The strict, slot-only contact-name correction (issue #450), a second layer behind the
 * recognizer's hotwords. It runs on a final transcript only, before it is sent, and only ever
 * rewrites the name right after a command, against the whole contact book:
 *
 * - It acts only when the transcript opens with exactly `TEXT`, `CALL` or `SEND A MESSAGE TO`,
 *   or when its first word fuses `TEXT` or `CALL` with a name (`TEXTMAN`). A fused word later in
 *   a sentence, or an ordinary word such as `TEXTBOOK`, is never touched.
 * - A pronoun or a filler word in the slot is left alone, so "call me when you land" stays.
 * - A slot whose first word is exactly the first word of a saved name or nickname is left alone,
 *   so the resolver decides (and asks when the name is shared). A shared first name followed by
 *   the message ("BEN CAN YOU") must never become one specific person.
 * - Only the slot's first word is ever rewritten, and only to a one-word name (a one-word
 *   contact, a one-word nickname, or a first name). A two-word span is never rewritten: matching
 *   two words let a first name plus the first word of the message ("BENN CAN") bind a surname
 *   nobody said, and after the first-name rule above it repaired almost nothing. So a last name
 *   is never added, and "call John" with two Johns is still asked about.
 * - The word needs at least 3 letters (`CALL NO` must not become Noah) and must sit within
 *   [THRESHOLD] of the name.
 * - It abstains when a rival (within [RIVAL_MARGIN] of the best, or a homophone of it) names a
 *   different set of people, so an ambiguous name is never resolved silently.
 *
 * A fused first word is scored whole against the command plus each one-word name (`TEXTMAN`
 * against `TEXTMOM`), because splitting it first throws away most of the evidence: `MAN` alone
 * is 0.58 from `MOM`, the whole word 0.23. A fused `CALL` must also have the rest of the word
 * alone within [THRESHOLD] of the name, so a surname such as Callahan or Callaway never becomes
 * a call command.
 *
 * A wrong rewrite is still caught before anything happens: `send_sms` and `place_call` read the
 * resolved contact back for confirmation. Thresholds and the distance are the ones measured in
 * the #450 investigation, where this rule never produced a wrong contact.
 *
 * Arguments:
 *     contacts: The whole contact book, not only the boosted contacts.
 */
class TranscriptNameCorrector(contacts: List<ContactEntry>) {
    /** One one-word name a word may be rewritten to, and the contacts it names. */
    private class Candidate(val word: String, val people: Set<Int>) {
        val joined: String = word.replace("'", "")
    }

    /**
     * The name slot of a transcript.
     *
     * Arguments:
     *     start: Index of the slot's first word.
     *     resolved: The leading slot words that name a saved contact, or null when none do.
     */
    class NameSlot(val start: Int, val resolved: List<String>?)

    private val candidates: List<Candidate>
    private val firstWords: Set<String>
    private val fullNames: List<List<String>>

    init {
        val people = linkedMapOf<String, MutableSet<Int>>()
        val names = linkedSetOf<List<String>>()
        contacts.forEachIndexed { index, contact ->
            if (contact.numbers.isEmpty()) return@forEachIndexed
            for (raw in listOf(contact.displayName) + contact.nicknames) {
                val words = HotwordPhrases.normalize(raw)?.split(' ') ?: continue
                // A one-word name as saved, or the first name of a longer one, since the resolver
                // opens "JOHN SMITH" from "JOHN" too.
                people.getOrPut(words.first()) { mutableSetOf() } += index
                // The Mac's text spells a title out (`Dr.` is DOCTOR), so match that form too.
                names += words
                names += words.map { TITLE_ABBREVIATIONS[it] ?: it }
            }
        }
        candidates = people.map { (word, owners) -> Candidate(word, owners) }
        firstWords = people.keys
        fullNames = names.sortedByDescending { it.size }
    }

    /**
     * [raw] with the name after its opening command corrected, or [raw] unchanged when the rules
     * above do not allow a rewrite.
     *
     * Arguments:
     *     raw: The recognizer's final text, uppercase and unpunctuated.
     */
    fun correct(raw: String): String {
        val words = raw.trim().split(WHITESPACE).filter(String::isNotEmpty)
        if (words.isEmpty() || candidates.isEmpty()) return raw
        val command = COMMANDS.firstOrNull { words.take(it.size) == it }
        val corrected =
            if (command != null) {
                correctSlot(words.drop(command.size))?.let { command + it }
            } else {
                correctFused(words)
            }
        return corrected?.joinToString(" ") ?: raw
    }

    /**
     * The name slot of [text], an already corrected transcript: where the slot starts after an
     * exact command, and the words at its start that name a saved contact. Those are a full saved
     * name or nickname when the slot opens with one, else its first word when that is a saved
     * first word. A title-led slot (`DOCTOR`, `MISTER`, or the abbreviation `DR`) resolves only
     * on a full saved name, since the title alone names no one. Null when [text] has no exact
     * command or nothing follows it.
     *
     * Arguments:
     *     text: The recognizer's text, uppercase and unpunctuated, after [correct].
     */
    fun nameSlot(text: String): NameSlot? {
        val words = text.trim().split(WHITESPACE).filter(String::isNotEmpty)
        val command = COMMANDS.firstOrNull { words.take(it.size) == it }
        val slot = words.drop(command?.size ?: words.size)
        if (command == null || slot.isEmpty() || candidates.isEmpty()) return null
        val full = fullNames.firstOrNull { it.size > 1 && slot.take(it.size) == it }
        val resolved =
            when {
                full != null -> full
                slot.first() in TITLES || slot.first() in TITLE_ABBREVIATIONS -> null
                slot.first() in firstWords -> listOf(slot.first())
                else -> null
            }
        return NameSlot(command.size, resolved)
    }

    /** The slot after an exact command with its first word rewritten to a name, or null to leave it. */
    private fun correctSlot(slot: List<String>): List<String>? {
        val word = slot.firstOrNull()?.replace("'", "").orEmpty()
        val eligible = word.length >= MIN_SPAN_LETTERS && slot.first() !in PROTECTED && !alreadyNamed(slot)
        val name = if (eligible) pick(word) { it.joined } else null
        return name?.let { listOf(it.word) + slot.drop(1) }
    }

    /**
     * Whether [slot] is the resolver's to decide: its first word is exactly the first word of a
     * saved name or nickname. The resolver then finds that person, or asks between everyone who
     * shares the name. A misheard surname after a real first name ("JOHN SMYTH") is left as
     * heard, and the resolver reports it as not found, which is safe.
     */
    private fun alreadyNamed(slot: List<String>): Boolean = slot.first() in firstWords

    /** A fused first word (`TEXTMAN`) split and corrected, or null to leave the transcript. */
    private fun correctFused(words: List<String>): List<String>? {
        val first = words.first()
        val command = FUSED_COMMANDS.firstOrNull { first.startsWith(it) } ?: return null
        val rest = first.removePrefix(command).replace("'", "")
        val eligible = first !in ENGLISH_WORDS && rest.length >= MIN_SPAN_LETTERS && rest !in PROTECTED
        val name = if (eligible) pick(first.replace("'", "")) { command + it.joined } else null
        // A surname that starts with "Call" (Callahan, Callaway) shares four letters with every
        // CALL<name>, so a fused CALL also needs the rest of the word alone to be close to the
        // name. TEXT keeps the whole-token score, which is what recovers TEXTMAN: MAN alone is
        // 0.58 from MOM.
        val accepted = name?.takeIf { command != CALL || Phonetics.distance(rest, it.joined) <= THRESHOLD + EPSILON }
        return accepted?.let { listOf(command, it.word) + words.drop(1) }
    }

    /**
     * The candidate closest to [word], each compared as [spelled], or null when none is within
     * [THRESHOLD] or a rival naming different people is about as close.
     */
    private fun pick(
        word: String,
        spelled: (Candidate) -> String,
    ): Candidate? {
        val scored = candidates.map { it to Phonetics.distance(word, spelled(it)) }
        val best = scored.minByOrNull { it.second }
        return best?.takeIf { it.second <= THRESHOLD + EPSILON && !contested(it, scored) }?.first
    }

    /**
     * Whether another candidate naming different people is within [RIVAL_MARGIN] of [best], or
     * sounds the same as it (JOHN and JON).
     */
    private fun contested(
        best: Pair<Candidate, Double>,
        scored: List<Pair<Candidate, Double>>,
    ): Boolean {
        val (name, distance) = best
        return scored.any { (other, otherDistance) ->
            other !== name &&
                other.people != name.people &&
                (otherDistance <= distance + RIVAL_MARGIN + EPSILON || Phonetics.homophone(other.joined, name.joined))
        }
    }

    companion object {
        /** The furthest a span may be from a name and still be rewritten to it. */
        const val THRESHOLD: Double = 0.34

        /** How close a rival naming someone else may come before the correction abstains. */
        const val RIVAL_MARGIN: Double = 0.1

        /** Fewest letters a span needs before it is told apart from an ordinary short word. */
        const val MIN_SPAN_LETTERS: Int = 3

        // Floating-point slack, so 0.24 + 0.1 still counts as within 0.34.
        private const val EPSILON = 1e-9

        private val WHITESPACE = Regex("""\s+""")

        private val COMMANDS =
            listOf(listOf("SEND", "A", "MESSAGE", "TO"), listOf("TEXT"), listOf("CALL"))

        /** Titles the Mac's text expands (`Dr.` is `DOCTOR`) that open a name without being one. */
        private val TITLES = setOf("DOCTOR", "MISTER", "MISSUS", "MISS", "SAINT", "PROFESSOR")

        private val TITLE_ABBREVIATIONS =
            mapOf(
                "DR" to "DOCTOR",
                "MR" to "MISTER",
                "MRS" to "MISSUS",
                "MS" to "MISS",
                "ST" to "SAINT",
                "PROF" to "PROFESSOR",
            )

        private const val CALL = "CALL"
        private val FUSED_COMMANDS = listOf("TEXT", CALL)

        /** Pronouns and filler that open a slot without naming anyone. */
        private val PROTECTED =
            setOf(
                "ME", "MYSELF", "HIM", "HIMSELF", "HIS", "HER", "HERS", "HERSELF", "US", "THEY",
                "THEM", "THEIR", "YOU", "IT", "BACK", "THE", "A", "AN", "MY", "YOUR", "TO",
                "EVERYONE", "EVERYBODY", "SOMEONE", "ANYONE", "HOME", "WORK", "NOW", "LATER",
            )

        /** English words that start with TEXT or CALL, which a fused first word must not be. */
        private val ENGLISH_WORDS =
            setOf(
                "TEXTBOOK", "TEXTBOOKS", "TEXTED", "TEXTER", "TEXTERS", "TEXTING", "TEXTILE",
                "TEXTILES", "TEXTUAL", "TEXTUALLY", "TEXTURE", "TEXTURED", "TEXTURES", "TEXTURAL",
                "TEXTURING", "CALLED", "CALLER", "CALLERS", "CALLING", "CALLINGS", "CALLABLE",
                "CALLBACK", "CALLBACKS", "CALLOUS", "CALLOUSLY", "CALLUS", "CALLUSES", "CALLUSED",
                "CALLOW", "CALLOUT", "CALLOUTS", "CALLIGRAPHY", "CALLIGRAPHER", "CALLISTHENICS",
            )
    }
}
