// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.settings

import kotlinx.coroutines.test.runTest
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

/**
 * Unit tests for [InMemoryConnectionSettingsRepository], the pre-transport store that
 * stands in for the DataStore-backed one (docs/specs/config-and-secrets.md section 9).
 * A `null` value means the app has not yet been paired with a Mac, so the tests pin the
 * unconfigured start, the save, and the clear that a re-pair triggers.
 */
class InMemoryConnectionSettingsRepositoryTest {
    private val settings =
        ConnectionSettings(
            macNodeId = "2764843cf230ae041398e141bab711e4cd79d139ae44fc584a6bf4e508505bce",
        )

    @Test
    fun startsUnconfiguredByDefault() =
        runTest {
            val repository = InMemoryConnectionSettingsRepository()
            assertNull(repository.settings.value)
        }

    @Test
    fun exposesTheSeededValue() =
        runTest {
            val repository = InMemoryConnectionSettingsRepository(initial = settings)
            assertEquals(settings, repository.settings.value)
        }

    @Test
    fun saveReplacesTheCurrentValue() =
        runTest {
            val repository = InMemoryConnectionSettingsRepository()
            repository.save(settings)
            assertEquals(settings, repository.settings.value)
        }

    @Test
    fun clearReturnsToUnconfigured() =
        runTest {
            val repository = InMemoryConnectionSettingsRepository(initial = settings)
            repository.clear()
            assertNull(repository.settings.value)
        }
}
