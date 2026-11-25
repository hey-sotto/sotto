// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.diagnostics

import org.junit.Assert.assertTrue
import org.junit.Test
import java.lang.reflect.Modifier

/**
 * The privacy guard: an event is a closed set of numbers, booleans and fixed enums. A String
 * field (an exception message, a URL, a contact name) fails the build here, so free text cannot
 * reach the log by accident (issue #464).
 */
class DiagnosticsSchemaTest {
    private val allowed: Set<Class<*>> =
        setOf(
            java.lang.Long.TYPE,
            java.lang.Long::class.java,
            Integer.TYPE,
            Integer::class.java,
            java.lang.Float.TYPE,
            java.lang.Float::class.java,
            java.lang.Boolean.TYPE,
            java.lang.Boolean::class.java,
            DeviceContext::class.java,
        )

    private fun offenders(type: Class<*>): List<String> =
        type.declaredFields
            .filter { !Modifier.isStatic(it.modifiers) && !it.isSynthetic }
            .filter { it.type !in allowed && !it.type.isEnum }
            .map { "${type.simpleName}.${it.name}: ${it.type.simpleName}" }

    @Test
    fun noEventPropertyCanCarryFreeText() {
        val offenders =
            listOf(LinkEvent::class.java, WakeEvent::class.java, TurnEvent::class.java, DeviceContext::class.java)
                .flatMap(::offenders)

        assertTrue("free-form fields in the diagnostics schema: $offenders", offenders.isEmpty())
    }

    @Test
    fun theGuardWouldCatchAStringField() {
        class Leaky(
            @Suppress("unused") val message: String,
        )

        assertTrue(offenders(Leaky::class.java).isNotEmpty())
    }
}
