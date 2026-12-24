// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.fastpath

import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.jsonArray
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import java.time.LocalTime
import java.util.regex.Pattern

/** Loads the shared data file the Gradle build copies in as a test resource. */
object FastPathFixture {
    val contract: FastPathContract by lazy {
        FastPathContract.parse(resourceText("/fast-path.json") ?: error("fast-path.json missing"))
    }

    /**
     * The JDK's `\w \d \b` are ASCII-only unless `UNICODE_CHARACTER_CLASS` is set, while ICU (ART) and
     * Python `re` are Unicode-aware, so the unit tests compile with the flag to match both. ART
     * rejects the flag, so it may live only under `src/test` (`FastPathRegexFlagGuardTest`).
     */
    val unicodeCompile: (String) -> Pattern = { Pattern.compile(it, Pattern.UNICODE_CHARACTER_CLASS) }

    val matcher: FastPathMatcher by lazy { FastPathMatcher(contract, unicodeCompile) }

    val replies: FastPathReplies by lazy { FastPathReplies(contract) }

    /** The held-out file's text, or null while the lead has not added it. */
    fun heldOutText(): String? = resourceText("/fast-path-heldout.json")

    /** The text of every held-out entry (the file is a bare array or an object with `near_misses`). */
    fun heldOutTexts(): List<String> {
        val root = Json.parseToJsonElement(checkNotNull(heldOutText()))
        val entries: JsonArray = (root as? JsonArray) ?: root.jsonObject.getValue("near_misses").jsonArray
        return entries.map { it.jsonObject.getValue("text").jsonPrimitive.content }
    }

    /** The clocks the grammar corpus is proven at, so no alarm hour depends on one `now`. */
    val clocks: List<LocalTime> =
        listOf(LocalTime.of(0, 0), LocalTime.of(6, 30), LocalTime.of(12, 0), LocalTime.of(18, 45))

    private fun resourceText(path: String): String? =
        FastPathFixture::class.java.getResourceAsStream(path)?.use { it.readBytes().toString(Charsets.UTF_8) }
}
