// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.fastpath

import androidx.test.ext.junit.runners.AndroidJUnit4
import androidx.test.platform.app.InstrumentationRegistry
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonElement
import kotlinx.serialization.json.JsonNull
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.booleanOrNull
import kotlinx.serialization.json.longOrNull
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertTrue
import org.junit.Test
import org.junit.runner.RunWith
import java.time.LocalTime

/**
 * Builds the matcher from the shipped asset and runs the whole `fast-path.json` corpus on ART.
 *
 * The JVM tests run on the JDK, whose `Pattern` accepts flags (`UNICODE_CHARACTER_CLASS`) that
 * Android's ICU-backed `Pattern` rejects with IllegalArgumentException, so a matcher that cannot be
 * built on a phone passed every JVM test and sent every spoken turn to the Mac. This is the gate
 * for that class of bug. It needs a device or emulator
 * (`./gradlew :app:connectedDebugAndroidTest`); it is not part of the JVM gate.
 */
@RunWith(AndroidJUnit4::class)
class FastPathInstrumentedTest {
    private val contract: FastPathContract by lazy {
        val assets = InstrumentationRegistry.getInstrumentation().targetContext.assets
        FastPathContract.parse(assets.open("fast-path.json").use { it.readBytes().toString(Charsets.UTF_8) })
    }
    private val matcher: FastPathMatcher by lazy { FastPathMatcher(contract) }
    private val clocks = listOf(LocalTime.of(0, 0), LocalTime.of(6, 30), LocalTime.of(12, 0), LocalTime.of(18, 45))

    private fun JsonElement.toPlain(): Any? =
        when (this) {
            is JsonNull -> null
            is JsonPrimitive -> if (isString) content else booleanOrNull ?: longOrNull?.toInt() ?: content
            is JsonObject -> mapValues { it.value.toPlain() }
            is JsonArray -> map { it.toPlain() }
        }

    private fun report(failures: List<String>) {
        assertTrue("${failures.size} failures:\n" + failures.take(40).joinToString("\n"), failures.isEmpty())
    }

    @Test
    fun theMatcherBuildsAndMatchesTheTimeQuestion() {
        val match = matcher.match("WHAT TIME IS IT", emptySet(), LocalTime.of(9, 0))

        assertNotNull(match)
        assertEquals("time", match?.intent)
    }

    @Test
    fun everyPositiveMatchesWithItsIntentToolAndArguments() {
        val failures = mutableListOf<String>()
        for (entry in contract.positives) {
            val words = matcher.contactWords(entry.contacts)
            for (clock in entry.now?.let { listOf(LocalTime.parse(it)) } ?: clocks) {
                val match = matcher.match(entry.text, words, clock)
                // An alarm with no meridiem depends on the clock, so only a pinned `now` fixes its time.
                val clockFree = entry.now == null && match != null && "time" in match.arguments
                failures +=
                    when {
                        match == null -> "declined '${entry.text}' at $clock"
                        match.intent != entry.intent || match.tool != entry.tool ->
                            "'${entry.text}' gave ${match.intent}/${match.tool}"
                        clockFree || match.arguments == entry.arguments.toPlain() -> continue
                        else -> "'${entry.text}' args ${match.arguments}"
                    }
            }
        }
        report(failures)
    }

    @Test
    fun everyNearMissDeclinesAtEveryClock() {
        val failures = mutableListOf<String>()
        for (entry in contract.nearMisses) {
            val words = matcher.contactWords(entry.contacts)
            for (clock in clocks) {
                matcher.match(entry.text, words, clock)?.let { failures += "[${entry.category}] matched '${entry.text}'" }
            }
        }
        report(failures)
    }

    @Test
    fun everyScreenVectorGivesItsOutcome() {
        val failures = mutableListOf<String>()
        for (v in contract.screenVectors) {
            val result = matcher.screen(v.text, matcher.contactWords(v.contacts))
            val ok =
                if (v.passes) {
                    result.passes && result.remainder == v.remainder
                } else {
                    !result.passes && result.step == v.step && (v.word == null || result.word == v.word)
                }
            if (!ok) failures += "'${v.text}' expected ${v.passes}/${v.step} got $result"
        }
        report(failures)
    }
}
