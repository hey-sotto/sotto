// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.session

import kotlinx.coroutines.test.runTest
import org.junit.Assert.assertEquals
import org.junit.Test

/**
 * Unit tests for [InMemorySessionStateRepository], the pre-DataStore store that stands
 * in for the persisted one, mirroring how the connection settings repository ships an
 * in-memory stub until the transport lands. Unlike the settings store there is no
 * unconfigured state: a session always has a value, defaulting to the empty session, so
 * the tests pin the empty default, a seeded value, and the save that replaces it.
 */
class InMemorySessionStateRepositoryTest {
    private val session =
        SessionState(selectedProjectId = "planning", draft = "half a thought")

    @Test
    fun startsEmptyByDefault() =
        runTest {
            val repository = InMemorySessionStateRepository()
            assertEquals(SessionState(), repository.state.value)
        }

    @Test
    fun exposesTheSeededValue() =
        runTest {
            val repository = InMemorySessionStateRepository(initial = session)
            assertEquals(session, repository.state.value)
        }

    @Test
    fun saveReplacesTheCurrentValue() =
        runTest {
            val repository = InMemorySessionStateRepository()
            repository.save(session)
            assertEquals(session, repository.state.value)
        }
}
