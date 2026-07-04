// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.session

import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow

/**
 * Reads and writes the app's [SessionState], the last-open project and its unsent draft
 * (design doc: prefs live in DataStore, not Room). Unlike the connection settings, a
 * session always has a value, defaulting to the empty [SessionState] on first launch, so
 * there is no unconfigured `null` and no `clear`.
 *
 * Callers depend only on this narrow interface, not on the storage mechanism. The real
 * implementation persists to Android DataStore; tests and the pre-DataStore build use
 * [InMemorySessionStateRepository], mirroring how the chat, projects, and connection
 * settings each ship a stub until the transport lands. The DataStore backend should
 * debounce draft writes since [ConversationViewModel][com.doyledit.sotto.chat.ConversationViewModel]
 * saves on every keystroke.
 */
interface SessionStateRepository {
    /** The current session, defaulting to the empty [SessionState] before anything is saved. */
    val state: StateFlow<SessionState>

    /**
     * Persists [state] as the current session, replacing any prior value.
     *
     * @param state the session snapshot to store.
     */
    suspend fun save(state: SessionState)
}

/**
 * An in-memory [SessionStateRepository] that holds the value for the process lifetime.
 * It stands in for the DataStore-backed store until persistence is wired, and backs the
 * unit tests. Swapping in the real store changes nothing upstream.
 *
 * @param initial the seeded session, or the empty [SessionState] to start a fresh launch.
 */
class InMemorySessionStateRepository(
    initial: SessionState = SessionState(),
) : SessionStateRepository {
    private val backing = MutableStateFlow(initial)

    override val state: StateFlow<SessionState> = backing.asStateFlow()

    override suspend fun save(state: SessionState) {
        backing.value = state
    }
}
