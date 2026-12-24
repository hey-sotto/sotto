// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.diagnostics

import kotlinx.serialization.ExperimentalSerializationApi
import kotlinx.serialization.Serializable
import kotlinx.serialization.descriptors.PolymorphicKind
import kotlinx.serialization.descriptors.PrimitiveKind
import kotlinx.serialization.descriptors.SerialDescriptor
import kotlinx.serialization.descriptors.SerialKind
import kotlinx.serialization.descriptors.StructureKind
import kotlinx.serialization.descriptors.elementDescriptors
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * The privacy guard: an event is a closed set of numbers, booleans and fixed enums. A String
 * field (an exception message, a URL, a contact name) fails the build here, so free text cannot
 * reach the log by accident (issue #464).
 *
 * The guard walks the serializer descriptor of [DiagnosticsEvent], so a new subtype or a new
 * nested type is inspected without anyone adding it to a list.
 */
@OptIn(ExperimentalSerializationApi::class)
class DiagnosticsSchemaTest {
    private val allowedPrimitives =
        setOf(PrimitiveKind.BOOLEAN, PrimitiveKind.INT, PrimitiveKind.LONG, PrimitiveKind.FLOAT)

    private fun offenders(
        descriptor: SerialDescriptor,
        path: String,
    ): List<String> =
        when (val kind = descriptor.kind) {
            is PrimitiveKind -> if (kind in allowedPrimitives) emptyList() else listOf("$path: $kind")
            SerialKind.ENUM -> emptyList()
            StructureKind.CLASS ->
                (0 until descriptor.elementsCount).flatMap {
                    offenders(descriptor.getElementDescriptor(it), "$path.${descriptor.getElementName(it)}")
                }
            // Element 0 is the "type" discriminator (a String by design); element 1 holds the subtypes.
            PolymorphicKind.SEALED ->
                descriptor.getElementDescriptor(1).elementDescriptors.flatMap { offenders(it, it.serialName) }
            else -> listOf("$path: $kind")
        }

    private fun subtypes(): List<SerialDescriptor> =
        DiagnosticsEvent.serializer().descriptor.getElementDescriptor(1).elementDescriptors.toList()

    @Test
    fun noEventPropertyCanCarryFreeText() {
        val offenders = offenders(DiagnosticsEvent.serializer().descriptor, "DiagnosticsEvent")

        assertTrue("free-form fields in the diagnostics schema: $offenders", offenders.isEmpty())
    }

    @Test
    fun theGuardSeesEverySubtypeOfTheSealedEvent() {
        assertEquals(
            setOf("link", "wake", "turn", "fastpath", "fastpath_fault", "mac_upload"),
            subtypes().map { it.serialName }.toSet(),
        )
    }

    @Test
    fun theGuardWouldCatchAStringField() {
        assertTrue(offenders(Leaky.serializer().descriptor, "Leaky").isNotEmpty())
    }

    @Test
    fun theGuardWouldCatchAListOrANestedStringField() {
        assertTrue(offenders(LeakyList.serializer().descriptor, "LeakyList").isNotEmpty())
        assertTrue(offenders(LeakyNested.serializer().descriptor, "LeakyNested").isNotEmpty())
    }
}

@Serializable
private class Leaky(
    val message: String,
)

@Serializable
private class LeakyList(
    val parts: List<Int>,
)

@Serializable
private class LeakyNested(
    val inner: Leaky,
)
