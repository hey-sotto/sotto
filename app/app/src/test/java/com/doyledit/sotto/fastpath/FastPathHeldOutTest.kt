// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.fastpath

import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.jsonArray
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * Runs the independently written held-out set (`docs/specs/fast-path-heldout.json`); it must exist.
 * Every entry must decline: one false match fails the gate. The file is absent until the lead
 * adds it, and nothing in the matcher may be tuned against it.
 */
class FastPathHeldOutTest {
    @Test
    fun no_held_out_entry_matches() {
        val text = checkNotNull(FastPathFixture.heldOutText()) { "docs/specs/fast-path-heldout.json is missing" }
        val root = Json.parseToJsonElement(text)
        val entries: JsonArray = (root as? JsonArray) ?: root.jsonObject.getValue("near_misses").jsonArray
        val failures = mutableListOf<String>()
        for (element in entries) {
            val entry: JsonObject = element.jsonObject
            val raw = entry.getValue("text").jsonPrimitive.content
            val names = entry["contacts"]?.jsonArray?.map { it.jsonPrimitive.content }.orEmpty()
            for (clock in FastPathFixture.clocks) {
                val match = FastPathFixture.matcher.match(raw, FastPathFixture.matcher.contactWords(names), clock)
                if (match != null) failures += "matched '$raw' as ${match.intent} at $clock"
            }
        }
        assertTrue("${failures.size} false matches:\n" + failures.take(40).joinToString("\n"), failures.isEmpty())
    }
}
