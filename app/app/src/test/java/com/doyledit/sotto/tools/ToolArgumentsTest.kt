// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.tools

import com.doyledit.sotto.tools.ToolArguments.bool
import com.doyledit.sotto.tools.ToolArguments.int
import com.doyledit.sotto.tools.ToolArguments.string
import kotlinx.serialization.json.JsonNull
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.put
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

/**
 * Unit tests for [ToolArguments], the shared typed readers every native executor uses. They
 * pin the defense-in-depth rules the executors rely on: a JSON null is not the string "null",
 * a blank string is treated as absent, and a wrong-typed field reads as null rather than
 * coercing.
 */
class ToolArgumentsTest {
    @Test
    fun stringReadsNonBlankValues() {
        val obj = buildJsonObject { put("a", "hi") }
        assertEquals("hi", obj.string("a"))
    }

    @Test
    fun stringTreatsNullBlankAndMissingAsAbsent() {
        val obj =
            buildJsonObject {
                put("nullv", JsonNull)
                put("blank", "   ")
            }
        assertNull(obj.string("nullv"))
        assertNull(obj.string("blank"))
        assertNull(obj.string("missing"))
    }

    @Test
    fun stringDoesNotReadANumberOrBoolean() {
        val obj =
            buildJsonObject {
                put("n", 5)
                put("b", true)
            }
        assertNull("a JSON number is not a string argument", obj.string("n"))
        assertNull("a JSON boolean is not a string argument", obj.string("b"))
    }

    @Test
    fun intReadsIntegersOnly() {
        val obj =
            buildJsonObject {
                put("n", 42)
                put("s", "42")
                put("nullv", JsonNull)
            }
        assertEquals(42, obj.int("n"))
        assertNull("a string is not an integer argument", obj.int("s"))
        assertNull(obj.int("nullv"))
        assertNull(obj.int("missing"))
    }

    @Test
    fun boolReadsBooleansOnly() {
        val obj =
            buildJsonObject {
                put("t", true)
                put("s", "true")
            }
        assertEquals(true, obj.bool("t"))
        assertNull("a string is not a boolean argument", obj.bool("s"))
        assertNull(obj.bool("missing"))
    }

    @Test
    fun stringFromLiteralNullPrimitiveIsNull() {
        // A JsonPrimitive holding the characters "null" as a real string value is still a string.
        val obj = buildJsonObject { put("v", JsonPrimitive("null")) }
        assertEquals("null", obj.string("v"))
    }
}
