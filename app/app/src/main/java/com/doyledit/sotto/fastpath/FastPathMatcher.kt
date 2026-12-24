// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

@file:Suppress("ReturnCount")

package com.doyledit.sotto.fastpath

import java.time.LocalTime
import java.util.regex.Pattern

/**
 * A fast-path match.
 *
 * Arguments:
 *   intent: The intent name (`timer`, `alarm`, `flashlight`, `battery`, `play`, `pause`, `stop`,
 *     `next`, `previous` or `time`).
 *   tool: The phone tool to run, or null for the time intent, which the phone answers itself.
 *   arguments: The tool arguments: `duration_seconds` (Int), `time` (`HH:MM`), `on` (Boolean) or
 *     `action` (the intent name for media), empty for battery and time.
 */
data class FastPathMatch(
    val intent: String,
    val tool: String?,
    val arguments: Map<String, Any>,
)

/**
 * The phone's fast-path matcher (design sections 1 and 5): the shared screen, the contact-word
 * check, then a whole-sentence grammar with slots and bounds. A request that does not match
 * exactly one result declines (null) and goes to the Mac as it always did.
 *
 * It is the Kotlin twin of `server/orchestrator/tests/fast_path_reference.py`, and the corpus in
 * `docs/specs/fast-path.json` locks the two together. Pure JVM; no Android types.
 *
 * Arguments:
 *   contract: The parsed data file.
 *   compile: How the screen compiles its pattern; production keeps the default, a JVM test injects
 *     one that adds `UNICODE_CHARACTER_CLASS` (see [FastPathScreen]).
 */
class FastPathMatcher(
    private val contract: FastPathContract,
    compile: (String) -> Pattern = Pattern::compile,
) {
    private val numbers = FastPathNumbers(contract.grammar.numberWords)
    private val screen = FastPathScreen(contract, numbers, compile)
    private val ignoredWords = contract.screen.contact.ignoreWords.toSet()
    private val clock = FastPathClock(contract.grammar, numbers)
    private val lights = contract.grammar.lightWords.map { it.split(" ") }.toSet()
    private val intents =
        contract.grammar.intents.map { spec -> Compiled(spec, spec.templates.map(FastPathNode::parse)) }

    private class Compiled(val spec: FastPathContract.IntentSpec, val templates: List<List<FastPathNode>>)

    /**
     * Normalize contact names into the words the contact check compares against (`screen.contact`
     * in the data file). Each name or nickname is read on its own: one of more than the allowed
     * words (a business such as "Happy Time Dental") contributes nothing, a shorter one contributes
     * its words minus the function words no one is named.
     *
     * Arguments:
     *   names: Display names and nicknames from the phone's contact book.
     */
    fun contactWords(names: List<String>): Set<String> =
        names
            .map(screen::normalize)
            .filter { it.size <= contract.screen.contact.maxNameWords }
            .flatMap { it - ignoredWords }
            .toSet()

    /**
     * Every literal word in the grammar's templates, light words, meridiem phrases and number
     * words, for the test that proves the veto list shares none of them.
     */
    fun templateWords(): Set<String> =
        buildSet {
            contract.grammar.intents.flatMap { it.templates }.forEach { addAll(FastPathNode.literalWords(it)) }
            contract.grammar.lightWords.forEach { addAll(it.split(" ")) }
            contract.grammar.meridiem.phrases.forEach { addAll(it.phrase.split(" ")) }
            addAll(numbers.numberWords)
        }

    /**
     * Run the shared screen, then the contact check.
     *
     * Arguments:
     *   rawTranscript: The recognizer's corrected text or a typed message.
     *   contactWords: Normalized contact words from [contactWords].
     */
    fun screen(
        rawTranscript: String,
        contactWords: Set<String>,
    ): FastPathScreenResult {
        val result = screen.run(rawTranscript)
        if (!result.passes) return result
        val hit = result.remainder.orEmpty().split(" ").firstOrNull { it in contactWords }
        return if (hit == null) result else FastPathScreenResult(false, step = "contact", word = hit)
    }

    /**
     * Match a request against the fast-path grammar.
     *
     * Arguments:
     *   rawTranscript: The recognizer's corrected text or a typed message.
     *   contactWords: Normalized contact words from [contactWords]; any word in common declines.
     *   now: The phone's local time, used to resolve an alarm hour that carries no meridiem.
     *
     * Returns:
     *   The match, or null when the request must go to the Mac.
     */
    fun match(
        rawTranscript: String,
        contactWords: Set<String>,
        now: LocalTime,
    ): FastPathMatch? {
        val screened = screen(rawTranscript, contactWords)
        if (!screened.passes) return null
        val words = screened.remainder.orEmpty().split(" ")
        val walker = FastPathWalker(words, ::parseSlot)
        val found = LinkedHashSet<FastPathMatch>()
        for (compiled in intents) {
            for (template in compiled.templates) {
                walker.walk(template, 0, emptyMap()) { end, env ->
                    if (end == words.size) build(compiled.spec, env, words, now)?.let(found::add)
                }
            }
        }
        return found.singleOrNull()
    }

    private fun parseSlot(
        name: String,
        words: List<String>,
    ): Any? =
        when (name) {
            "count" -> if (numbers.count(words) != null || words == listOf("a") || words == listOf("an")) true else null
            "unit" -> if (words.size == 1) numbers.unit(words[0]) else null
            "duration" -> numbers.parseDuration(words)
            "clock" -> clock.parse(words)
            "light" -> if (words in lights) true else null
            else -> null
        }

    private fun build(
        spec: FastPathContract.IntentSpec,
        env: Map<String, FastPathSlotValue>,
        words: List<String>,
        now: LocalTime,
    ): FastPathMatch? {
        val args = mutableMapOf<String, Any>()
        when (spec.argument) {
            "duration_seconds" -> args[spec.argument] = durationSeconds(env) ?: return null
            "time" -> {
                @Suppress("UNCHECKED_CAST")
                val candidates = env.getValue("clock").value as List<Int>
                args[spec.argument] = clock.resolve(candidates, now)
            }
            "on" -> args[spec.argument] = "on" in words && "off" !in words
            "action" -> args[spec.argument] = spec.intent
        }
        return FastPathMatch(spec.intent, spec.tool, args)
    }

    private fun durationSeconds(env: Map<String, FastPathSlotValue>): Int? {
        env["duration"]?.let { return it.value as Int }
        val count = env.getValue("count").words
        val unit = env.getValue("unit").words[0]
        return numbers.total(numbers.countUnitSeconds(count, unit))
    }
}
