// SPDX-License-Identifier: AGPL-3.0-or-later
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
 * - A two-word span maps only to a two-word name and a one-word span only to a one-word name
 *   (a one-word contact, a nickname, or a first name), so it never adds a last name the
 *   transcript did not have, and "call John" with two Johns is still asked about.
 * - A span needs at least 3 letters (`CALL NO` must not become Noah) and must sit within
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
    /** One name a span may be rewritten to, and the contacts it names. */
    private class Candidate(val words: List<String>, val people: Set<Int>) {
        val joined: String = words.joinToString("").replace("'", "")
    }

    private val candidates: List<Candidate>
    private val firstWords: Set<String>

    init {
        val people = linkedMapOf<List<String>, MutableSet<Int>>()
        val first = mutableSetOf<String>()
        contacts.forEachIndexed { index, contact ->
            if (contact.numbers.isEmpty()) return@forEachIndexed
            for (raw in listOf(contact.displayName) + contact.nicknames) {
                val words = HotwordPhrases.normalize(raw)?.split(' ') ?: continue
                first += words.first()
                // The name as saved (one or two words), and the first name of a longer one, since
                // the resolver opens "JOHN SMITH" from "JOHN" too.
                if (words.size <= 2) people.getOrPut(words) { mutableSetOf() } += index
                if (words.size > 1) people.getOrPut(words.take(1)) { mutableSetOf() } += index
            }
        }
        candidates = people.map { (words, owners) -> Candidate(words, owners) }
        firstWords = first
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

    /** The slot after an exact command with its name rewritten, or null to leave it. */
    private fun correctSlot(slot: List<String>): List<String>? {
        val eligible = slot.isNotEmpty() && slot.first() !in PROTECTED && !alreadyNamed(slot)
        return (if (eligible) pickSpan(slot) else null)?.let { (name, size) -> name.words + slot.drop(size) }
    }

    /**
     * The name for the opening span of [slot] and how many words it replaces, or null. The
     * two-word span is tried first; the one-word span only when no two-word name is close.
     */
    private fun pickSpan(slot: List<String>): Pair<Candidate, Int>? {
        var outcome: Pick = Pick.NoneClose
        var size = 0
        for (span in SPAN_SIZES.filter { it <= slot.size }) {
            val letters = slot.take(span).joinToString("").replace("'", "")
            size = span
            // A span too short to tell a name from a word (NO, MA, ZO) ends the search.
            outcome =
                if (letters.length < MIN_SPAN_LETTERS) {
                    Pick.Abstain
                } else {
                    pick(letters, candidates.filter { it.words.size == span }) { it.joined }
                }
            if (outcome != Pick.NoneClose) break
        }
        return (outcome as? Pick.Found)?.let { it.candidate to size }
    }

    /**
     * Whether [slot] is the resolver's to decide: its first word is exactly the first word of a
     * saved name or nickname. The resolver then finds that person, or asks between everyone who
     * shares the name. Fuzzy-matching the two-word span instead would turn a shared first name
     * plus the first word of the message ("BEN CAN" with two Bens) into one specific person
     * nobody named, eat a word of the message, and send an unspoken surname to the Mac. The price
     * is that a misheard surname after a real first name ("JOHN SMYTH") is left as heard.
     */
    private fun alreadyNamed(slot: List<String>): Boolean = slot.first() in firstWords

    /** A fused first word (`TEXTMAN`) split and corrected, or null to leave the transcript. */
    private fun correctFused(words: List<String>): List<String>? {
        val first = words.first()
        val command = FUSED_COMMANDS.firstOrNull { first.startsWith(it) } ?: return null
        val rest = first.removePrefix(command).replace("'", "")
        val eligible = first !in ENGLISH_WORDS && rest.length >= MIN_SPAN_LETTERS && rest !in PROTECTED
        val pick =
            if (eligible) {
                pick(first.replace("'", ""), candidates.filter { it.words.size == 1 }) { command + it.joined }
            } else {
                Pick.NoneClose
            }
        val name = (pick as? Pick.Found)?.candidate
        // A surname that starts with "Call" (Callahan, Callaway) shares four letters with every
        // CALL<name>, so a fused CALL also needs the rest of the word alone to be close to the
        // name. TEXT keeps the whole-token score, which is what recovers TEXTMAN: MAN alone is
        // 0.58 from MOM.
        val accepted = name?.takeIf { command != CALL || Phonetics.distance(rest, it.joined) <= THRESHOLD + EPSILON }
        return accepted?.let { listOf(command) + it.words + words.drop(1) }
    }

    /** What [pick] made of a span. */
    private sealed interface Pick {
        /** One name, close enough and uncontested. */
        class Found(val candidate: Candidate) : Pick

        /** Leave the span alone: a rival naming different people is about as close, or it is too short. */
        data object Abstain : Pick

        /** Nothing within [THRESHOLD]. */
        data object NoneClose : Pick
    }

    /** The candidate in [pool] closest to [span], each compared as [spelled]. */
    private fun pick(
        span: String,
        pool: List<Candidate>,
        spelled: (Candidate) -> String,
    ): Pick {
        val scored = pool.map { it to Phonetics.distance(span, spelled(it)) }
        val best = scored.minByOrNull { it.second }
        return when {
            best == null || best.second > THRESHOLD + EPSILON -> Pick.NoneClose
            contested(best, scored) -> Pick.Abstain
            else -> Pick.Found(best.first)
        }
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

        // Prefer the two-word (full name) reading when it is close enough.
        private val SPAN_SIZES = listOf(2, 1)

        private val WHITESPACE = Regex("""\s+""")

        private val COMMANDS =
            listOf(listOf("SEND", "A", "MESSAGE", "TO"), listOf("TEXT"), listOf("CALL"))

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
