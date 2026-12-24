// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.fastpath

import kotlinx.serialization.ExperimentalSerializationApi
import kotlinx.serialization.Serializable
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonElement
import kotlinx.serialization.json.JsonNamingStrategy
import kotlinx.serialization.json.JsonObject

/**
 * The phone's reading of `docs/specs/fast-path.json`, the data file the Mac's reply path and
 * this matcher are both locked to (fast-path design sections 1, 4 and 5).
 *
 * Pure JVM: the app hands [parse] the text of its `fast-path.json` asset and the unit tests hand
 * it the same file as a resource. Fields the matcher does not use are ignored.
 */
@Serializable
data class FastPathContract(
    val screen: ScreenSpec,
    val grammar: GrammarSpec,
    val replies: RepliesSpec,
    val positives: List<Positive> = emptyList(),
    val nearMisses: List<NearMiss> = emptyList(),
    val screenVectors: List<ScreenVector> = emptyList(),
) {
    /** The shared screen section. */
    @Serializable
    data class ScreenSpec(
        val maxWords: Int,
        val politePrefixes: List<String>,
        val politeSuffixes: List<String>,
        val veto: Map<String, List<String>>,
        val vetoContractionSuffix: String,
        val contact: ContactSpec,
        val normalization: Normalization,
    )

    /**
     * The contact check's rule: a name of more than [maxNameWords] words contributes no words, a
     * shorter one contributes its words minus [ignoreWords].
     */
    @Serializable
    data class ContactSpec(
        val maxNameWords: Int,
        val ignoreWords: List<String>,
        val rule: String,
    )

    /** The normalization character sets and the dotted-meridiem pattern. */
    @Serializable
    data class Normalization(
        val apostropheLookalikes: String,
        val sentencePunctuation: String,
        val lineBreaks: String,
        val digitJoiners: String,
        val dottedMeridiemPattern: String,
    )

    /** The grammar section: templates, light words, number words, clock and meridiem tables. */
    @Serializable
    data class GrammarSpec(
        val intents: List<IntentSpec>,
        val lightWords: List<String>,
        val numberWords: NumberWords,
        val clock: ClockSpec,
        val meridiem: MeridiemSpec,
    )

    /** One intent: its tool, the argument it carries, and its whole-sentence templates. */
    @Serializable
    data class IntentSpec(
        val intent: String,
        val tool: String? = null,
        val argument: String? = null,
        val templates: List<String>,
    )

    /** Number words one to nineteen and the tens. */
    @Serializable
    data class NumberWords(val ones: Map<String, Int>, val tens: Map<String, Int>)

    /** The fixed clock hours of noon and midnight. */
    @Serializable
    data class ClockSpec(val noon: Int, val midnight: Int)

    /** The meridiem phrases. */
    @Serializable
    data class MeridiemSpec(val phrases: List<MeridiemPhrase>)

    /** One meridiem phrase, the hours it accepts and the hour it reads as midnight. */
    @Serializable
    data class MeridiemPhrase(
        val phrase: String,
        val period: String,
        val hours: List<Int>,
        val midnightHours: List<Int> = emptyList(),
    )

    /** The reply vocabulary and its vectors. */
    @Serializable
    data class RepliesSpec(
        val timer: String,
        val alarm: String,
        val battery: String,
        val batteryCharging: String,
        val flashlightOn: String,
        val flashlightOff: String,
        val media: Map<String, String>,
        val time: String,
        val failure: String,
        val failureActions: Map<String, String>,
        val durationVectors: List<DurationVector> = emptyList(),
        val durationInvalidSeconds: List<Int> = emptyList(),
        val replyVectors: List<ReplyVector> = emptyList(),
    )

    /** A duration in seconds and its spoken form. */
    @Serializable
    data class DurationVector(val seconds: Int, val text: String)

    /** A tool call, its result and the reply the Mac renders (null when no reply is allowed). */
    @Serializable
    data class ReplyVector(
        val tool: String,
        val arguments: JsonObject,
        val output: JsonElement,
        val reply: String? = null,
        val status: String? = null,
    )

    /** A request that must match, with the match it must give. */
    @Serializable
    data class Positive(
        val text: String,
        val intent: String,
        val tool: String? = null,
        val arguments: JsonObject,
        val reply: String? = null,
        val now: String? = null,
        val contacts: List<String> = emptyList(),
    )

    /** A request that must decline. */
    @Serializable
    data class NearMiss(
        val text: String,
        val category: String,
        val contacts: List<String> = emptyList(),
    )

    /** A screen vector: the outcome of the shared screen (and the contact step) for a text. */
    @Serializable
    data class ScreenVector(
        val text: String,
        val passes: Boolean,
        val remainder: String? = null,
        val step: String? = null,
        val word: String? = null,
        val contacts: List<String> = emptyList(),
    )

    companion object {
        @OptIn(ExperimentalSerializationApi::class)
        private val json =
            Json {
                ignoreUnknownKeys = true
                namingStrategy = JsonNamingStrategy.SnakeCase
            }

        /**
         * Parse the data file.
         *
         * Arguments:
         *   text: The full text of `fast-path.json`.
         *
         * Returns:
         *   The parsed contract.
         */
        fun parse(text: String): FastPathContract = json.decodeFromString(serializer(), text)
    }
}
