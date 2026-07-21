// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.models

import kotlinx.coroutines.flow.toList
import kotlinx.coroutines.runBlocking
import org.junit.Assert.assertThrows
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * With no Mac paired there is nothing to manage, and the picker must say so rather than
 * pretend. Every operation fails loudly: a stub that echoed a switch back or completed a
 * pull instantly would put a checkmark on an unpinned model and post a "download complete"
 * notification for a download that never ran.
 */
class UnpairedModelsClientTest {
    @Test
    fun everyOperationFailsWhileUnpaired() {
        assertThrows(IllegalStateException::class.java) {
            runBlocking { UnpairedModelsClient.catalog() }
        }
        assertThrows(IllegalStateException::class.java) {
            runBlocking { UnpairedModelsClient.setActive("gemma4:26b") }
        }
        assertThrows(IllegalStateException::class.java) {
            runBlocking { UnpairedModelsClient.pull("gemma4:26b").toList() }
        }
    }

    @Test
    fun theFailureTellsTheUserToPair() {
        val failure =
            assertThrows(IllegalStateException::class.java) {
                runBlocking { UnpairedModelsClient.catalog() }
            }

        assertTrue(failure.message!!.contains("Pair your Mac"))
    }
}
