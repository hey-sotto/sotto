// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.settings

import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow

/**
 * Reads and writes the app's [ConnectionSettings], the pinned Mac node address and its
 * transport knobs (docs/specs/config-and-secrets.md section 9). A `null` value means
 * the app has not been paired with a Mac yet, the valid and expected first-run state.
 *
 * Callers depend only on this narrow interface, not on the storage mechanism. The real
 * implementation persists to Android DataStore; tests and the pre-transport build use
 * [InMemoryConnectionSettingsRepository], mirroring how the chat and projects clients
 * ship a stub until the transport lands.
 */
interface ConnectionSettingsRepository {
    /** The current settings, or `null` while the app is unconfigured. */
    val settings: StateFlow<ConnectionSettings?>

    /**
     * Persists [settings] as the pinned connection, replacing any prior value.
     *
     * @param settings the validated settings to store.
     */
    suspend fun save(settings: ConnectionSettings)

    /** Forgets the pinned Mac, returning the app to the unconfigured state. */
    suspend fun clear()
}

/**
 * An in-memory [ConnectionSettingsRepository] that holds the value for the process
 * lifetime. It stands in for the DataStore-backed store until persistence is wired, and
 * backs the unit tests. Swapping in the real store changes nothing upstream.
 *
 * @param initial the seeded value, or `null` to start unconfigured.
 */
class InMemoryConnectionSettingsRepository(
    initial: ConnectionSettings? = null,
) : ConnectionSettingsRepository {
    private val backing = MutableStateFlow(initial)

    override val settings: StateFlow<ConnectionSettings?> = backing.asStateFlow()

    override suspend fun save(settings: ConnectionSettings) {
        backing.value = settings
    }

    override suspend fun clear() {
        backing.value = null
    }
}
